"""Comparative runs with the two native controls and a complete factorial."""

from concurrent.futures import ThreadPoolExecutor
from random import Random
from time import perf_counter

from opentelemetry.trace import NoOpTracer

from agentplan_aepm.ir import canonical
from agentplan_aepm.optimize import optimize
from agentplan_aepm.runtime import execute_candidate
from agentplan_aepm.validation import Gates, select_best, validate
from examples.policy_agent import historical_expense
from experiments.measure import Meter, measure

GATES = Gates(max_mean_cost_ratio=1)
MAIN = (
    "original",
    "manual_static",
    "harness",
    "context",
    "inference",
    "joint",
    "full_agentplan",
)
CONTROLS = ("executor_baseline", "harness_context", "harness_inference", "context_inference")


def model_config(plan):
    return next(node.inference for node in plan.nodes if node.kind == "model")


def manual_static(inputs, config, inference):
    """Handwritten control with parallel lookups, one policy document and one efficient call."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        profile = pool.submit(config.tools["employee"], {"person": inputs["person"]}, ())
        expense = pool.submit(
            config.tools["request"],
            {"amount": inputs["amount"], "category": inputs["category"]},
            (),
        )
        employee = profile.result()
        request = expense.result()
    payload = canonical(
        {
            "arguments": {"employee": employee, "audit": employee, "request": request},
            "context": (config.contexts["expense-policy"],),
        }
    )
    provider = config.providers[inference.provider]
    return provider.generate(inference, payload, provider.count_input(inference, payload)).value


def freeze(plan, tuning, choices, runtime, registry, tuning_repeats):
    start = perf_counter()
    candidates = optimize(plan, plan.version + 1, alternatives=choices)
    generation_ms = (perf_counter() - start) * 1000
    tuning_meter = Meter()
    instrumented = tuning_meter.attach(runtime)
    start = perf_counter()
    reports = tuple(
        validate(plan, candidate, tuning, instrumented, GATES, tuning_repeats)
        for candidate in candidates
    )
    tuning_ms = (perf_counter() - start) * 1000
    start = perf_counter()
    best = select_best(reports)
    joint = next(candidate for candidate in candidates if candidate.ref == best.candidate)
    selection_ms = (perf_counter() - start) * 1000
    start = perf_counter()
    registry.put(plan, *candidates)
    for report in reports:
        registry.record(report, approve=report.candidate == best.candidate)
    registration_ms = (perf_counter() - start) * 1000
    return (
        joint,
        candidates,
        reports,
        {
            "generation_ms": generation_ms,
            "paired_validation_ms": tuning_ms,
            "selection_ms": selection_ms,
            "registration_and_approval_ms": registration_ms,
            "paired_attempts": len(candidates) * len(tuning) * tuning_repeats,
            "validation_work": tuning_meter.counts(),
            "candidate_count": len(candidates),
            "selected": joint.ref.model_dump(),
        },
    )


def factorial(plan, joint, model_choice):
    specs = {
        "harness": ("parallelize", "deduplicate", "enable-cache"),
        "context": ("reduce-context",),
        "inference": (f"select-model:{model_choice.model_id}",),
    }
    combinations = {
        "harness": ("harness",),
        "context": ("context",),
        "inference": ("inference",),
        "harness_context": ("harness", "context"),
        "harness_inference": ("harness", "inference"),
        "context_inference": ("context", "inference"),
    }
    arms = {"executor_baseline": plan, "joint": joint}
    overhead = {}
    for key, layers in combinations.items():
        start = perf_counter()
        current = plan
        for layer in layers:
            for transform in specs[layer]:
                variants = optimize(current, current.version + 1, alternatives=(model_choice,))
                current = next(p for p in variants if p.changes == (transform,))
        arms[key] = current
        overhead[key] = (perf_counter() - start) * 1000
    return arms, overhead


def evaluate(plan, joint, model_choice, fixtures, config, registry, repetitions, seed):
    arms, overhead = factorial(plan, joint, model_choice)
    reference = model_config(plan)
    efficient = reference.model_copy(
        update={"model": model_choice.model, "provider": model_choice.provider}
    )
    joint_config = model_config(joint)
    assert (
        joint_config == efficient and len(joint.nodes) == 3 and len(joint_config.system_prompt) > 0
    )
    tracer = NoOpTracer()

    def binding(candidate):
        return lambda inputs, runtime: execute_candidate(candidate, inputs, runtime)

    run = {key: binding(candidate) for key, candidate in arms.items()}
    run["original"] = lambda inputs, runtime: historical_expense(inputs, runtime, reference, tracer)
    run["manual_static"] = lambda inputs, runtime: manual_static(inputs, runtime, efficient)
    run["full_agentplan"] = lambda inputs, runtime: registry.enforce(joint.ref, inputs, runtime)
    rng = Random(seed)
    rows = []
    for repeat in range(repetitions):
        blocks = [(group, case) for group, cases in fixtures.items() for case in cases]
        rng.shuffle(blocks)
        for group, case in blocks:
            order = list(MAIN + CONTROLS)
            rng.shuffle(order)
            for position, arm in enumerate(order):
                rows.append(
                    {
                        "split": group,
                        "case": case.id,
                        "repeat": repeat,
                        "position": position,
                        "arm": arm,
                        **measure(run[arm], config, case),
                    }
                )
    return rows, overhead

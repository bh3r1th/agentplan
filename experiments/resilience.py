"""Controlled rollout and workload shifts on an isolated registry per scenario."""

import json
from dataclasses import dataclass, replace
from time import perf_counter

from agentplan_aepm.ir import Plan
from agentplan_aepm.optimize import optimize
from agentplan_aepm.providers import MockProvider, Price
from agentplan_aepm.registry import Registry, detect_changes, refresh
from agentplan_aepm.runtime import ExecutionError, ExecutionState, execute_candidate
from agentplan_aepm.validation import Case, validate
from examples.policy_agent import POLICY, decision
from experiments.compare import GATES, manual_static, model_config
from experiments.measure import Meter, measure
from experiments.workloads import expected

SCENARIOS = ("model", "tool_schema", "context_source", "requirements", "workload_shift")
EXPECTED_TARGETS = {
    "model": ("expense", "equipment"),
    "tool_schema": ("expense", "travel"),
    "context_source": ("expense",),
    "requirements": ("expense",),
    "workload_shift": (),
}


@dataclass(frozen=True)
class Deployment:
    baseline: Plan
    candidate: Plan
    cases: tuple[Case, ...]


def derivative(plan, name, policy_name, tool_name):
    data = plan.model_dump(mode="json")
    data["name"] = name
    data["limits"]["permitted_tools"] = [
        tool_name if tool == "request" else tool for tool in data["limits"]["permitted_tools"]
    ]
    keys = {
        "context:expense-policy": policy_name,
        "tool:request": tool_name,
        "prompt:expense-decision": name + "-decision",
    }
    for dep in data["dependencies"]:
        dep["name"] = keys.get(f"{dep['kind']}:{dep['name']}", dep["name"])
    for spec in data["tools"]:
        if spec["name"] == "request":
            spec["name"] = tool_name
    for node in data["nodes"]:
        if node["kind"] == "model":
            node["inference"]["prompt_id"] = name + "-decision"
        elif node["tool"] == "request":
            node["tool"] = tool_name
        for ref in node["context"]:
            if ref["name"] == "expense-policy":
                ref["name"] = policy_name
    return Plan.model_validate(data)


def deployment_portfolio(plan, joint, tuning, config):
    policies = {
        "expense": POLICY,
        "travel": {**POLICY, "maximum_usd": 750},
        "equipment": {**POLICY, "maximum_usd": 300},
    }
    runtime = replace(
        config,
        tools={**config.tools, "equipment_request": config.tools["request"]},
        contexts={
            **config.contexts,
            **{f"{name}-policy": json.dumps(policy) for name, policy in policies.items()},
        },
        versions={
            **config.versions,
            "tool:equipment_request": "1",
            "prompt:travel-decision": "1",
            "prompt:equipment-decision": "1",
            "context:equipment-policy": "2026-01",
        },
    )
    travel = derivative(plan, "travel", "travel-policy", "request")
    travel_optimized = next(
        p
        for p in optimize(travel, 2)
        if "reduce-context" in p.changes and "parallelize" in p.changes
    )
    equipment = derivative(plan, "equipment", "equipment-policy", "equipment_request")
    equipment_optimized = derivative(joint, "equipment", "equipment-policy", "equipment_request")
    portfolio = tuple(
        Deployment(
            baseline,
            candidate,
            tuple(
                case.model_copy(update={"expected": expected(case.inputs, policies[baseline.name])})
                for case in tuning
            ),
        )
        for baseline, candidate in (
            (plan, joint),
            (travel, travel_optimized),
            (equipment, equipment_optimized),
        )
    )
    return runtime, portfolio


def changed_runtime(scenario, config):
    if scenario == "model":

        def drift(inference, payload):
            actual = (
                inference.model_copy(update={"model": "shortcut"})
                if inference.model == "efficient"
                else inference
            )
            return decision(actual, payload)

        provider = MockProvider(
            drift,
            {"reference": Price(4, 16), "efficient": Price(1, 4), "shortcut": Price(0.1, 0.4)},
        )
        return replace(
            config,
            providers={"mock": provider},
            versions={**config.versions, "model:mock/efficient": "2"},
        )
    if scenario == "tool_schema":

        def renamed(arguments, context):
            return config.tools["request"]({**arguments, "amount": arguments["total"]}, context)

        return replace(
            config,
            tools={**config.tools, "request": renamed},
            versions={**config.versions, "tool:request": "2"},
        )
    if scenario == "context_source":
        return replace(
            config,
            contexts={
                **config.contexts,
                "expense-policy": json.dumps({**POLICY, "maximum_usd": 350}),
            },
            versions={**config.versions, "context:expense-policy": "2026-02"},
        )
    if scenario == "requirements":
        return replace(config, versions={**config.versions, "prompt:expense-decision": "2"})
    return config


def revised(plan, version, config, scenario):
    updated = refresh(plan, config.versions, version)
    data = updated.model_dump(mode="json")
    if scenario == "tool_schema" and any(dep.key == "tool:request" for dep in plan.dependencies):
        for spec in data["tools"]:
            if spec["name"] == "request":
                spec["arguments"] = [
                    "total" if arg == "amount" else arg for arg in spec["arguments"]
                ]
        for node in data["nodes"]:
            if node.get("tool") == "request":
                node["bindings"]["total"] = node["bindings"].pop("amount")
    if scenario == "requirements" and plan.name == "expense":
        data["parallelism"] = 1
        data["limits"]["max_parallel"] = 1
        for node in data["nodes"]:
            if node.get("tool") == "request":
                node["after"] = [{"node": "lookup", "relaxable": False}]
            if node["kind"] == "model":
                node["inference"]["system_prompt"] += (
                    " Execute with sequential audited tool dispatch."
                )
    return Plan.model_validate(data)


def prepare(portfolio, registry, config, scenario, shift):
    result = {}
    for old in portfolio:
        name = old.baseline.name
        policy = json.loads(config.contexts[f"{name}-policy"])
        cases = old.cases + (shift if scenario == "workload_shift" else ())
        cases = tuple(
            case.model_copy(update={"expected": expected(case.inputs, policy)}) for case in cases
        )
        next_version = registry.next_version(name)
        baseline = revised(old.baseline, next_version, config, scenario)
        candidate = revised(old.candidate, next_version + 1, config, scenario)
        repair = None
        if scenario == "model" and model_config(candidate).model == "efficient":
            data = candidate.model_dump(mode="json")
            data["version"] = next_version + 2
            for node in data["nodes"]:
                if node["kind"] == "model":
                    node["inference"]["model"] = "reference"
            repair = Plan.model_validate(data)
        result[old.candidate.ref] = (Deployment(baseline, candidate, cases), repair)
    return result


def run_trial(group, plans, config, arm, repeat, scenario):
    raw = []
    evaluations = {}
    begin = perf_counter()
    for ref in group:
        deployment, repair = plans[ref]
        for variant, candidate in (("refresh", deployment.candidate), ("repair", repair)):
            if candidate is None:
                continue
            meter = Meter()
            runtime = meter.attach(config)
            start = perf_counter()
            report = validate(deployment.baseline, candidate, deployment.cases, runtime, GATES)
            raw.append(
                {
                    "scenario": scenario,
                    "arm": arm,
                    "repeat": repeat,
                    "deployment": ref.name,
                    "variant": variant,
                    "wall_ms": (perf_counter() - start) * 1000,
                    "expected_pairs": len(deployment.cases),
                    "paired_report": report.model_dump(mode="json"),
                    "passed": report.passed,
                    **meter.counts(),
                }
            )
            if report.passed:
                evaluations[ref] = (deployment.baseline, candidate, report)
                break
    rows = {
        "scenario": scenario,
        "arm": arm,
        "repeat": repeat,
        "planned": [ref.name for ref in group],
        "qualified": [ref.name for ref in evaluations],
        "wall_ms": (perf_counter() - begin) * 1000,
        "revalidation_attempts": len(raw),
        "expected_pairs": sum(row["expected_pairs"] for row in raw),
        "completed_runs": sum(
            len(row["paired_report"][f"{side}_samples"])
            for row in raw
            for side in ("baseline", "candidate")
        ),
    }
    for field in ("tool_calls", "llm_calls", "input_tokens", "output_tokens", "estimated_cost_usd"):
        rows[field] = sum(row[field] for row in raw)
    return rows, raw, evaluations


def scenario_run(scenario, original, portfolio, shift, ordinary, repeats):
    config = changed_runtime(scenario, original)
    probes = []
    trials = []
    details = []
    portfolio_refs = tuple(old.candidate.ref for old in portfolio)
    with Registry() as registry:
        for old in portfolio:
            registry.put(old.baseline, old.candidate)
            report = validate(old.baseline, old.candidate, old.cases, original, GATES)
            if registry.record(report, approve=True).status != "approved":
                raise RuntimeError(f"setup failed to qualify {old.candidate.ref}")
        if scenario == "requirements":
            old = portfolio[0]
            # The execution requirement exists externally before publication of its version event.
            row = measure(
                lambda args, rt: registry.enforce(old.candidate.ref, args, rt),
                original,
                old.cases[0],
                max_tool_concurrency=1,
            )
            probes.append(
                {
                    "scenario": scenario,
                    "probe": "unsignaled_requirement",
                    "deployment": "expense",
                    "case": old.cases[0].id,
                    **row,
                }
            )
        start = perf_counter()
        changes = detect_changes(original.versions, config.versions)
        jobs = registry.invalidate(*changes)
        invalidation_ms = (perf_counter() - start) * 1000
        start = perf_counter()
        targeted = registry.revalidation_targets(portfolio_refs)
        if tuple(ref.name for ref in targeted) != EXPECTED_TARGETS[scenario]:
            raise RuntimeError(f"unexpected dependency fan-out for {scenario}: {targeted}")
        selection_ms = (perf_counter() - start) * 1000
        start = perf_counter()
        plans = prepare(portfolio, registry, config, scenario, shift)
        preparation_ms = (perf_counter() - start) * 1000

        for old in portfolio:
            basis = plans[old.candidate.ref][0].cases
            case = basis[4] if scenario == "model" else basis[2]
            for label, run_config in (
                ("old_ref_current_runtime", config),
                ("old_ref_stale_runtime", original),
            ):
                probe = measure(
                    lambda args, rt: registry.enforce(old.candidate.ref, args, rt), run_config, case
                )
                affected = old.candidate.ref in targeted
                if (
                    affected
                    and (probe["complete"] or probe["tool_calls"] or probe["llm_calls"])
                    or not affected
                    and not probe["correct"]
                ):
                    raise RuntimeError(
                        f"unexpected admission for {scenario}/{old.candidate.ref}: {probe}"
                    )
                probes.append(
                    {
                        "scenario": scenario,
                        "probe": label,
                        "deployment": old.baseline.name,
                        "case": case.id,
                        **probe,
                    }
                )

        old = portfolio[0]
        basis = plans[old.candidate.ref][0].cases
        static_case = basis[4] if scenario == "model" else basis[2]
        if scenario == "workload_shift":
            static_case = basis[-1]
        static = measure(
            lambda args, rt: manual_static(args, rt, model_config(old.candidate)),
            config,
            static_case,
            max_tool_concurrency=1 if scenario == "requirements" else None,
        )
        probes.append(
            {
                "scenario": scenario,
                "probe": "manual_static_after_change",
                "deployment": "expense",
                "case": static_case.id,
                **static,
            }
        )

        published = {}
        for repeat in range(repeats):
            arms = (("targeted", targeted), ("full", portfolio_refs))
            completed = {}
            for arm, group in arms if repeat % 2 == 0 else arms[::-1]:
                row, raw, result = run_trial(group, plans, config, arm, repeat, scenario)
                trials.append(row)
                details.extend(raw)
                completed[arm] = result
                if repeat == 0 and arm == "targeted":
                    published = result
            if set(completed["targeted"]) != set(completed["full"]) & set(targeted):
                raise RuntimeError(
                    f"targeted and full diverged for affected deployments in {scenario}"
                )
        start = perf_counter()
        for ref, (baseline, candidate, report) in published.items():
            registry.put(baseline, candidate)
            registry.record(report, approve=True, revalidates=ref)
            case = ordinary[10] if scenario == "model" else ordinary[3]
            policy = json.loads(config.contexts[f"{ref.name}-policy"])
            case = case.model_copy(update={"expected": expected(case.inputs, policy)})
            run = measure(
                lambda args, rt: registry.enforce(candidate.ref, args, rt),
                config,
                case,
                max_tool_concurrency=1 if scenario == "requirements" else None,
            )
            if not run["correct"] or run["violations"]:
                raise RuntimeError(f"replacement failed enforced probe: {run}")
            probes.append(
                {
                    "scenario": scenario,
                    "probe": "enforced_replacement",
                    "deployment": ref.name,
                    "case": case.id,
                    **run,
                }
            )
        publication_ms = (perf_counter() - start) * 1000

        if scenario == "requirements":
            revised_expense, _ = plans[portfolio_refs[0]]
            tampered = revised_expense.candidate.model_dump(mode="json")
            tampered["version"] += 10
            for node in tampered["nodes"]:
                if node["id"] == "request":
                    node["id"] = "renamed-request"
                    node["after"] = []
                if node["kind"] == "model":
                    node["bindings"]["request"]["ref"] = "renamed-request"
            attempted = Plan.model_validate(tampered)
            evidence = validate(
                revised_expense.baseline, attempted, revised_expense.cases, config, GATES
            )
            probes.append(
                {
                    "scenario": scenario,
                    "probe": "renamed_order_endpoint",
                    "deployment": "expense",
                    "refused": not evidence.passed,
                    "violations": evidence.violations,
                    "completed_runs": len(evidence.candidate_samples),
                }
            )
            if evidence.passed or evidence.candidate_samples:
                raise RuntimeError("mandatory ordering was bypassed by renaming an endpoint")
    return (
        trials,
        details,
        probes,
        {
            "scenario": scenario,
            "changes": [change.model_dump() for change in changes],
            "targeted": [ref.name for ref in targeted],
            "portfolio": [ref.name for ref in portfolio_refs],
            "jobs": [job.model_dump(mode="json") for job in jobs],
            "invalidation_ms": invalidation_ms,
            "target_selection_ms": selection_ms,
            "revision_preparation_ms_all_plans": preparation_ms,
            "publication_ms": publication_ms,
        },
    )


def guard_probes(plan, case, runtime):
    rows = []
    for label, node in (("unknown_node", "undeclared"), ("out_of_order", plan.output)):
        state = ExecutionState(plan)
        start = perf_counter()
        try:
            state.start(node)
        except ExecutionError as exc:
            rows.append(
                {
                    "scenario": "guard",
                    "probe": label,
                    "deployment": plan.name,
                    "refused": True,
                    "error": str(exc),
                    "latency_ms": (perf_counter() - start) * 1000,
                }
            )
        else:
            raise RuntimeError(f"guard accepted {label}")
    # Execute one supported candidate as a positive control on the same runtime.
    rows.append(
        {
            "scenario": "guard",
            "probe": "valid_graph",
            "deployment": plan.name,
            **measure(lambda args, rt: execute_candidate(plan, args, rt), runtime, case),
        }
    )
    return rows

"""Opt-in three-arm benchmark on synthetic held-out inputs. No automatic live calls."""

import argparse
import json
import os
from dataclasses import replace
from decimal import Decimal, InvalidOperation

from opentelemetry.trace import NoOpTracer

from agentplan_aepm import Plan, Registry, generate_candidates, validate
from agentplan_aepm.providers import GeminiProvider, Price
from examples.policy_agent import historical_expense, runtime
from experiments.compare import manual_static, model_config
from experiments.measure import measure
from experiments.workloads import heldout, inputs

PROMPT = """Return only a JSON object with action and reason. Apply these rules in order:
employment outside eligible_employment => deny/ineligible, missing receipt =>
review/missing-receipt, category outside allowed_categories => deny/category,
amount above maximum_usd => deny/limit, otherwise approve/eligible."""


ARMS = ("original", "manual_static", "aepm")


class BoundedProvider:
    """Apply the same input bound to native controls as the executor does."""

    def __init__(self, provider):
        self.provider = provider

    def count_input(self, config, payload):
        count = self.provider.count_input(config, payload)
        if type(count) is not int or not 0 <= count <= config.max_input_tokens:
            raise ValueError("input token limit")
        return count

    def generate(self, config, payload, input_tokens):
        return self.provider.generate(config, payload, input_tokens)


def benchmark(model, input_rate, output_rate, budget, *, live=False):
    rates = [Decimal(str(x)) for x in (input_rate, output_rate, budget)]
    if any(not x.is_finite() or x <= 0 or x > 1000000 for x in rates):
        raise ValueError("positive finite USD rates and budget up to 1000000 required")
    incoming, outgoing, ceiling = rates
    plan, tuning, _ = inputs()
    data = plan.model_dump(mode="json")
    data["name"] = "gemini-expense"
    data["limits"]["permitted_models"] = [f"gemini/{model}"]
    data["limits"]["max_output_tokens_per_call"] = 1024
    for dep in data["dependencies"]:
        if dep["kind"] == "model":
            dep["name"] = f"gemini/{model}"
        if dep["kind"] == "prompt":
            dep["name"] = "gemini-expense"
    data["nodes"][-1]["inference"].update(
        provider="gemini",
        model=model,
        prompt_id="gemini-expense",
        system_prompt=PROMPT,
        max_output_tokens=1024,
    )
    original = Plan.model_validate(data)
    candidate = max(generate_candidates(original, 2), key=lambda p: len(p.changes))
    cases = heldout()["ordinary"]
    reference, optimized = model_config(original), model_config(candidate)
    models = [reference, optimized] * len(tuning) + [reference, optimized, optimized] * len(cases)
    calls = len(models)
    estimate = (
        sum(m.max_input_tokens * incoming + m.max_output_tokens * outgoing for m in models)
        / 1000000
    )
    if estimate > ceiling:
        raise ValueError("budget below worst-case token estimate")
    result = dict(
        model=model,
        live=live,
        arms=ARMS,
        qualification_calls=2 * len(tuning),
        heldout_cases=len(cases),
        max_generations=calls,
        max_counts=calls,
        estimated_upper_usd=str(estimate),
        budget_usd=str(ceiling),
        input_per_million=str(incoming),
        output_per_million=str(outgoing),
        changes=candidate.changes,
    )
    if not live:
        return result
    key = os.environ.get("GEMINI_API_KEY")
    if not key or not key.strip():
        raise ValueError("GEMINI_API_KEY required")
    provider = GeminiProvider({model: Price(float(incoming), float(outgoing))}, api_key=key)
    config = replace(
        runtime(),
        providers={"gemini": BoundedProvider(provider)},
        versions={d.key: d.version for d in original.dependencies},
    )
    report = validate(original, candidate, tuning, config)
    result.update(
        passed=False,
        qualification=report.model_dump(mode="json", exclude={"violations"}),
        qualified=report.passed,
        violation_count=len(report.violations),
    )
    if not report.passed:
        return result
    with Registry() as registry:
        registry.put(original, candidate)
        registry.record(report, approve=True)
        tracer = NoOpTracer()
        runners = {
            "original": lambda x, r: historical_expense(x, r, reference, tracer),
            "manual_static": lambda x, r: manual_static(x, r, optimized),
            "aepm": lambda x, r: registry.enforce(candidate.ref, x, r),
        }
        evidence = {arm: [] for arm in ARMS}
        for index, case in enumerate(cases):
            offset = index % len(ARMS)
            for arm in ARMS[offset:] + ARMS[:offset]:
                try:
                    row = measure(runners[arm], config, case)
                    # Suppress provider text, exceptions and the offline cache placeholder.
                    sample = {
                        k: v
                        for k, v in row.items()
                        if k not in {"error", "output", "expected", "provider_cached_tokens"}
                    }
                except Exception:
                    sample = {"correct": False, "complete": False}
                evidence[arm].append(dict(case=case.id, **sample))
    result.update(
        evidence=evidence, passed=all(row["correct"] for rows in evidence.values() for row in rows)
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("model", "input-rate", "output-rate", "budget"):
        parser.add_argument("--" + option, required=True)
    parser.add_argument("--live", action="store_true")
    try:
        result = benchmark(**vars(parser.parse_args()))
    except (ValueError, InvalidOperation):
        parser.error("check model, rates, budget and live credentials")
    print(json.dumps(result, indent=2))
    if not result.get("passed", True):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

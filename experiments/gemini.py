"""Opt-in paired benchmark on synthetic held-out inputs. No automatic live calls."""

import argparse
import json
import os
from dataclasses import replace
from decimal import Decimal, InvalidOperation

from agentplan import Plan, generate_candidates, validate
from agentplan.ir import ModelNode
from agentplan.providers import GeminiProvider, Price
from examples.policy_agent import runtime
from experiments.workloads import heldout, inputs

PROMPT = """Return only a JSON object with action and reason. Apply these rules in order:
employment outside eligible_employment => deny/ineligible, missing receipt =>
review/missing-receipt, category outside allowed_categories => deny/category,
amount above maximum_usd => deny/limit, otherwise approve/eligible."""


def benchmark(model, input_rate, output_rate, budget, *, live=False):
    rates = [Decimal(str(x)) for x in (input_rate, output_rate, budget)]
    if any(not x.is_finite() or x <= 0 or x > 1000000 for x in rates):
        raise ValueError("positive finite USD rates and budget up to 1000000 required")
    incoming, outgoing, ceiling = rates
    data = inputs()[0].model_dump(mode="json")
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
    models = [
        node.inference
        for plan in (original, candidate)
        for node in plan.nodes
        if isinstance(node, ModelNode)
    ]
    calls = len(models) * len(cases)
    estimate = (
        len(cases)
        * sum(m.max_input_tokens * incoming + m.max_output_tokens * outgoing for m in models)
        / 1000000
    )
    if estimate > ceiling:
        raise ValueError("budget below worst-case token estimate")
    result = dict(
        model=model,
        live=live,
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
        providers={"gemini": provider},
        versions={d.key: d.version for d in original.dependencies},
    )
    report = validate(original, candidate, cases, config)
    # Provider exceptions can include credentials or request bodies.
    result.update(
        passed=report.passed,
        violation_count=len(report.violations),
        evidence=report.model_dump(mode="json", exclude={"violations"}),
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

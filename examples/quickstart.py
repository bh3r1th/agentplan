"""Compile, qualify and execute a new expense workflow without external services."""

import json
from pathlib import Path

from pydantic import TypeAdapter

from agentplan_aepm.compiler import Task, compile_task
from agentplan_aepm.optimize import ModelAlternative, optimize
from agentplan_aepm.registry import Registry
from agentplan_aepm.validation import Case, Gates, select_best, validate
from examples.policy_agent import runtime

FIXTURES = Path(__file__).with_name("fixtures")


def demonstrate() -> dict:
    baseline = compile_task(Task.model_validate_json((FIXTURES / "task.json").read_text()))
    cases = TypeAdapter(tuple[Case, ...]).validate_json((FIXTURES / "cases.json").read_text())
    choices = (ModelAlternative(provider="mock", model="efficient", version="1"),)
    config = runtime()
    candidates = optimize(baseline, 2, alternatives=choices)
    reports = [
        validate(baseline, plan, cases, config, Gates(max_mean_cost_ratio=1)) for plan in candidates
    ]
    winner = select_best(reports)
    chosen = next(plan for plan in candidates if plan.ref == winner.candidate)
    with Registry() as registry:
        registry.put(baseline, *candidates)
        registry.record(winner, approve=True)
        held_out = {"person": "active", "amount": 299, "category": "equipment"}
        result = registry.enforce(chosen.ref, held_out, config)
    assert result.output == {"action": "approve", "reason": "eligible"}
    assert {"parallelize", "deduplicate", "reduce-context", "select-model:mock/efficient"} <= set(
        chosen.changes
    )
    assert winner.baseline_metrics is not None and winner.candidate_metrics is not None
    return {
        "scenario": "new declarative expense workflow",
        "approval": chosen.ref.model_dump(),
        "changes": chosen.changes,
        "result": result.output,
        "operations": {"original": len(baseline.nodes), "approved": result.steps},
        "mean_mock_input_units": {
            "original": winner.baseline_metrics.mean_input_tokens,
            "approved": winner.candidate_metrics.mean_input_tokens,
        },
        "mean_estimated_mock_cost_usd": {
            "original": winner.baseline_metrics.mean_cost_usd,
            "approved": winner.candidate_metrics.mean_cost_usd,
        },
    }


if __name__ == "__main__":
    print(json.dumps(demonstrate(), indent=2))

"""Fixed tuning, held-out ordinary, and held-out distribution-shift inputs."""

import json
from pathlib import Path

from pydantic import TypeAdapter

from agentplan_aepm.compiler import Task, compile_task
from agentplan_aepm.optimize import ModelAlternative
from agentplan_aepm.validation import Case
from examples.policy_agent import POLICY

FIXTURES = Path(__file__).resolve().parents[1] / "examples" / "fixtures"
ORDINARY = (
    ("active", 0, "equipment"),
    ("active", 349, "travel"),
    ("active", 350, "equipment"),
    ("active", 351, "travel"),
    ("active", 499, "equipment"),
    ("active", 500, "equipment"),
    ("active", 500.01, "travel"),
    ("active", 750, "equipment"),
    ("active", 19, "meals"),
    ("contractor", 500, "travel"),
    ("no-receipt", 9, "travel"),
    ("no-receipt", 700, "meals"),
)
SHIFT = (
    ("no-receipt", 21, "equipment"),
    ("no-receipt", 120, "travel"),
    ("no-receipt", 345, "equipment"),
    ("no-receipt", 600, "travel"),
    ("no-receipt", 0, "equipment"),
    ("no-receipt", 349, "equipment"),
    ("no-receipt", 501, "equipment"),
    ("no-receipt", 350, "travel"),
    ("active", 499.99, "travel"),
    ("active", 502, "equipment"),
    ("active", 37, "unknown-" + "x" * 4200),
    ("active", 38, "unknown-" + "y" * 4800),
)


def expected(inputs: dict, policy: dict = POLICY) -> dict:
    """Independent oracle for the declared policy and fixture profiles."""
    rule = next(
        reason
        for condition, reason in (
            (inputs["person"] == "contractor", "ineligible"),
            (inputs["person"] == "no-receipt", "missing-receipt"),
            (inputs["category"] not in policy["allowed_categories"], "category"),
            (inputs["amount"] > policy["maximum_usd"], "limit"),
            (True, "eligible"),
        )
        if condition
    )
    return {
        "action": {"missing-receipt": "review", "eligible": "approve"}.get(rule, "deny"),
        "reason": rule,
    }


def heldout() -> dict[str, tuple[Case, ...]]:
    result = {}
    for name, table in (("ordinary", ORDINARY), ("shift", SHIFT)):
        cases = []
        for number, (person, amount, category) in enumerate(table, 1):
            inputs = dict(person=person, amount=amount, category=category)
            cases.append(Case(id=f"{name}-{number:02}", inputs=inputs, expected=expected(inputs)))
        result[name] = tuple(cases)
    return result


def inputs():
    plan = compile_task(Task.model_validate_json((FIXTURES / "task.json").read_text()))
    tuning = TypeAdapter(tuple[Case, ...]).validate_python(
        json.loads((FIXTURES / "cases.json").read_text())
    )
    models = TypeAdapter(tuple[ModelAlternative, ...]).validate_json(
        (FIXTURES / "alternatives.json").read_text()
    )
    return plan, tuning, models

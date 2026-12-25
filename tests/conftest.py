from pathlib import Path

import pytest
from pydantic import TypeAdapter

from agentplan_aepm.compiler import Task, compile_task
from agentplan_aepm.optimize import ModelAlternative, optimize
from agentplan_aepm.validation import Case
from examples.policy_agent import runtime

FIXTURES = Path(__file__).resolve().parents[1] / "examples" / "fixtures"


@pytest.fixture
def plan():
    return compile_task(Task.model_validate_json((FIXTURES / "task.json").read_text()))


@pytest.fixture
def cases():
    return TypeAdapter(tuple[Case, ...]).validate_json((FIXTURES / "cases.json").read_text())


@pytest.fixture
def runtime_config():
    return runtime()


@pytest.fixture
def candidates(plan):
    alternatives = TypeAdapter(tuple[ModelAlternative, ...]).validate_json(
        (FIXTURES / "alternatives.json").read_text()
    )
    return optimize(plan, plan.version + 1, alternatives=alternatives)

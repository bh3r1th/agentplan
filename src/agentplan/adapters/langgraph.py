"""Host approved execution as a LangGraph node."""

from collections.abc import Callable
from typing import TypedDict

from pydantic import JsonValue

from agentplan.ir import PlanRef
from agentplan.registry import Registry
from agentplan.runtime import Runtime


class PlanState(TypedDict, total=False):
    plan_inputs: dict[str, JsonValue]
    plan_result: dict[str, JsonValue]


def plan_node(
    registry_path: str, ref: PlanRef, runtime_factory: Callable[[], Runtime]
) -> Callable[[PlanState], PlanState]:
    """Return a StateGraph node that resolves approval on each invocation."""

    def run(state: PlanState) -> PlanState:
        with Registry(registry_path) as registry:
            result = registry.enforce(ref, state["plan_inputs"], runtime_factory())
        return {"plan_result": result.model_dump(mode="json")}

    return run

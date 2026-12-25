"""Compile declarative requirements and tool contracts into the Plan IR."""

from pydantic import Field

from agentplan_aepm.ir import (
    Artifact,
    Dependency,
    Limits,
    Name,
    Node,
    Plan,
    PlanRef,
    Positive,
    ToolSpec,
    Version,
    Workload,
)


class Task(Artifact):
    name: Name
    version: Version = 1
    inputs: tuple[Name, ...] = ()
    steps: tuple[Node, ...]
    output: Name
    tools: tuple[ToolSpec, ...] = ()
    dependencies: tuple[Dependency, ...] = ()
    limits: Limits = Field(default_factory=Limits)
    parallelism: Positive = 1
    workload: Workload | None = None
    fallback: PlanRef | None = None
    coverage_complete: bool = True


def compile_task(task: Task) -> Plan:
    data = task.model_dump(mode="json")
    data["nodes"] = data.pop("steps")
    declared = {dep.key for dep in task.dependencies}
    for spec in task.tools:
        if f"tool:{spec.name}" not in declared:
            data["dependencies"].append(
                Dependency(kind="tool", name=spec.name, version=spec.version).model_dump()
            )
    return Plan.model_validate(data)

"""Typed, versioned plan artifacts and their structural invariants."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Annotated, Literal, Self

import networkx as nx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

Name = Annotated[str, Field(min_length=1, pattern=r"^[A-Za-z0-9_.:/-]+$")]
ProviderName = Annotated[str, Field(min_length=1, pattern=r"^[A-Za-z0-9_.:-]+$")]
Version = Annotated[int, Field(ge=1)]
Positive = Annotated[int, Field(ge=1)]
DependencyKind = Literal["tool", "model", "prompt", "context"]


class Artifact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class PlanRef(Artifact):
    name: Name
    version: Version


class Dependency(Artifact):
    kind: DependencyKind
    name: Name
    version: Annotated[str, Field(min_length=1)]

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.name}"


class Binding(Artifact):
    source: Literal["input", "node", "literal"]
    ref: Name | None = None
    value: JsonValue = None

    @model_validator(mode="after")
    def check_source(self) -> Self:
        if self.source == "literal" and self.ref is None:
            return self
        if self.source != "literal" and self.ref is not None and self.value is None:
            return self
        raise ValueError("bindings must specify either a literal value or a reference")


class ControlEdge(Artifact):
    node: Name
    relaxable: bool = False


class ContextRef(Artifact):
    name: Name
    optional: bool = False


class ToolSpec(Artifact):
    name: Name
    version: Annotated[str, Field(min_length=1)]
    arguments: tuple[Name, ...] = ()
    pure: bool = False
    # Only exact deterministic calls may be reused. Pure calls may run in parallel.
    reusable: bool = False

    @model_validator(mode="after")
    def check_contract(self) -> Self:
        if len(set(self.arguments)) != len(self.arguments):
            raise ValueError("duplicate tool argument")
        if self.reusable and not self.pure:
            raise ValueError("reusable tools must be pure")
        return self


class Inference(Artifact):
    provider: ProviderName
    model: Name
    prompt_id: Name
    system_prompt: str
    temperature: Annotated[float, Field(ge=0, le=2)] = 0
    max_input_tokens: Positive = 4096
    max_output_tokens: Positive = 128
    reusable: bool = False

    @property
    def model_id(self) -> str:
        return f"{self.provider}/{self.model}"


class Operation(Artifact):
    id: Name
    bindings: dict[Name, Binding] = Field(default_factory=dict)
    after: tuple[ControlEdge, ...] = ()
    context: tuple[ContextRef, ...] = ()
    cache: bool = False


class ToolNode(Operation):
    kind: Literal["tool"] = "tool"
    tool: Name


class ModelNode(Operation):
    kind: Literal["model"] = "model"
    inference: Inference


Node = Annotated[ToolNode | ModelNode, Field(discriminator="kind")]


class Limits(Artifact):
    permitted_tools: frozenset[Name] = frozenset()
    permitted_models: frozenset[Name] = frozenset()
    max_nodes: Positive = 64
    max_parallel: Positive = 1
    max_input_tokens_per_call: Positive = 4096
    max_output_tokens_per_call: Positive = 128
    max_context_bytes: Annotated[int, Field(ge=0)] = 65536


class Workload(Artifact):
    """Routing eligibility, separate from non-negotiable resource limits."""

    max_bytes: Positive
    categories: dict[Name, tuple[str, ...]] = Field(default_factory=dict)

    def accepts(self, inputs: Mapping[str, JsonValue]) -> bool:
        return len(canonical(inputs).encode()) <= self.max_bytes and all(
            inputs.get(key) in values for key, values in self.categories.items()
        )


class Plan(Artifact):
    schema_version: Literal[1] = 1
    name: Name
    version: Version = 1
    inputs: tuple[Name, ...] = ()
    nodes: tuple[Node, ...]
    output: Name
    tools: tuple[ToolSpec, ...] = ()
    dependencies: tuple[Dependency, ...] = ()
    coverage_complete: bool = True
    executable: bool = True
    limits: Limits = Field(default_factory=Limits)
    parallelism: Positive = 1
    workload: Workload | None = None
    fallback: PlanRef | None = None
    derived_from: PlanRef | None = None
    changes: tuple[str, ...] = ()

    @property
    def ref(self) -> PlanRef:
        return PlanRef(name=self.name, version=self.version)

    @property
    def fingerprint(self) -> str:
        data = self.model_dump(mode="json")
        if self.workload is None:  # Preserve fingerprints of existing schema-v1 plans.
            del data["workload"]
        for key in ("permitted_tools", "permitted_models"):
            data["limits"][key].sort()
        return digest(data)

    def graph(self) -> nx.DiGraph[str]:
        graph: nx.DiGraph[str] = nx.DiGraph()
        graph.add_nodes_from(node.id for node in self.nodes)
        for node in self.nodes:
            graph.add_edges_from((edge.node, node.id) for edge in node.after)
            graph.add_edges_from(
                (binding.ref, node.id)
                for binding in node.bindings.values()
                if binding.source == "node" and binding.ref is not None
            )
        return graph

    @model_validator(mode="after")
    def check_graph(self) -> Self:
        ids = {node.id for node in self.nodes}
        if len(ids) != len(self.nodes) or self.output not in ids:
            raise ValueError("node IDs must be unique and the output must exist")
        if self.parallelism > self.limits.max_parallel:
            raise ValueError("parallelism exceeds the plan limit")
        if len(ids) > self.limits.max_nodes:
            raise ValueError("node limit exceeded")
        if self.workload and any(
            key not in self.inputs or not values for key, values in self.workload.categories.items()
        ):
            raise ValueError("workload categories require declared inputs and nonempty values")
        if len(set(self.inputs)) != len(self.inputs):
            raise ValueError("duplicate plan input")
        graph = self.graph()
        if set(graph) != ids or not nx.is_directed_acyclic_graph(graph):
            raise ValueError("plan must be an acyclic graph of declared nodes")
        if self.fallback is not None and self.fallback == self.ref:
            raise ValueError("fallback must target another revision")

        dependencies = {dep.key: dep.version for dep in self.dependencies}
        tools = {tool.name: tool for tool in self.tools}
        if len(dependencies) != len(self.dependencies) or len(tools) != len(self.tools):
            raise ValueError("dependency keys and tool specifications must be unique")
        for node in self.nodes:
            refs = [b.ref for b in node.bindings.values() if b.source == "input"]
            if set(refs) - set(self.inputs):
                raise ValueError(f"{node.id} references undeclared inputs")
            if isinstance(node, ToolNode):
                spec = tools.get(node.tool)
                if not spec or node.tool not in self.limits.permitted_tools:
                    raise ValueError(f"tool {node.tool} is not declared and permitted")
                if self.executable and set(node.bindings) != set(spec.arguments):
                    raise ValueError(f"{node.id} does not bind the tool's declared arguments")
                if node.cache and not spec.reusable:
                    raise ValueError(f"{node.id} cannot cache this tool")
                if self.executable and dependencies.get(f"tool:{node.tool}") != spec.version:
                    raise ValueError(f"missing matching dependency version for tool {node.tool}")
            else:
                inference = node.inference
                if inference.model_id not in self.limits.permitted_models:
                    raise ValueError(f"model {inference.model_id} is not permitted")
                if (
                    inference.max_input_tokens > self.limits.max_input_tokens_per_call
                    or inference.max_output_tokens > self.limits.max_output_tokens_per_call
                ):
                    raise ValueError(f"{node.id} inference exceeds plan token limits")
                if node.cache and not inference.reusable:
                    raise ValueError(f"{node.id} cannot cache this model call")
                if self.executable:
                    for key in (f"model:{inference.model_id}", f"prompt:{inference.prompt_id}"):
                        if key not in dependencies:
                            raise ValueError(f"missing dependency {key}")
            if self.executable:
                for context in node.context:
                    if f"context:{context.name}" not in dependencies:
                        raise ValueError(f"missing dependency for context {context.name}")
        return self

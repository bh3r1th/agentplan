"""Execute plans within explicit graph and dependency boundaries."""

import json
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from threading import Lock
from time import perf_counter
from typing import Any

from opentelemetry import trace
from opentelemetry.util.types import AttributeValue
from pydantic import JsonValue

from agentplan_aepm.ir import Artifact, ModelNode, Node, Plan, PlanRef, ToolNode, canonical, digest
from agentplan_aepm.providers import Provider, Usage

Tool = Callable[[dict[str, JsonValue], tuple[str, ...]], JsonValue]
tracer = trace.get_tracer("agentplan")


class PreflightError(ValueError):
    """The execution was refused before dispatching any operations."""


class ExecutionError(RuntimeError):
    """Execution failed after preflight. Tool effects may already have occurred."""


class ExecutionState:
    """Guard dispatch and completion transitions for one approved graph."""

    def __init__(self, plan: Plan) -> None:
        graph = plan.graph()
        self._parents = {node: frozenset(graph.predecessors(node)) for node in graph}
        self._parallelism = plan.parallelism
        self._running: set[str] = set()
        self._completed: set[str] = set()

    def ready(self, node: str) -> bool:
        return (
            node in self._parents
            and node not in self._running
            and node not in self._completed
            and self._parents[node] <= self._completed
        )

    def next_batch(self, nodes: tuple[Node, ...], pure_tools: set[str]) -> list[Node]:
        ready = [node for node in nodes if self.ready(node.id)]
        if not ready:
            raise ExecutionError("no authorized transition can complete the plan")
        batch: list[Node] = []
        for node in ready[: self._parallelism]:
            effectful = isinstance(node, ToolNode) and node.tool not in pure_tools
            if effectful and batch:
                break
            batch.append(node)
            if effectful:
                break
        return batch

    def start(self, node: str) -> None:
        if not self.ready(node) or len(self._running) >= self._parallelism:
            raise ExecutionError(f"unauthorized dispatch transition for {node}")
        self._running.add(node)

    def complete(self, node: str) -> None:
        if node not in self._running:
            raise ExecutionError(f"unauthorized completion transition for {node}")
        self._running.remove(node)
        self._completed.add(node)


@dataclass(frozen=True)
class Runtime:
    tools: Mapping[str, Tool] = field(default_factory=dict)
    providers: Mapping[str, Provider] = field(default_factory=dict)
    contexts: Mapping[str, str] = field(default_factory=dict)
    versions: Mapping[str, str] = field(default_factory=dict)


def _snapshot(runtime: Runtime) -> Runtime:
    return Runtime(
        dict(runtime.tools), dict(runtime.providers), dict(runtime.contexts), dict(runtime.versions)
    )


def _context_names(plan: Plan) -> set[str]:
    return {ref.name for node in plan.nodes for ref in node.context}


def _context_digests(runtime: Runtime, names: set[str]) -> dict[str, str]:
    return {name: digest(runtime.contexts[name]) for name in names if name in runtime.contexts}


@dataclass(frozen=True)
class _PreparedRun:
    plan: Plan
    inputs: dict[str, JsonValue]
    runtime: Runtime
    documents: dict[str, tuple[str, ...]]
    started: float


class StepResult(Artifact):
    value: JsonValue
    usage: Usage | None = None
    cache_hit: bool = False


class RunResult(Artifact):
    plan: PlanRef
    output: JsonValue
    latency_ms: float
    cost_usd: float
    input_tokens: int
    output_tokens: int
    steps: int
    cache_hits: int


def _preflight(
    plan: Plan, inputs: Mapping[str, JsonValue], runtime: Runtime
) -> dict[str, tuple[str, ...]]:
    if not plan.executable:
        raise PreflightError("discovered topology requires a verified declarative plan")
    if set(inputs) != set(plan.inputs):
        raise PreflightError("input keys must match the plan's declared inputs")
    stale = [dep.key for dep in plan.dependencies if runtime.versions.get(dep.key) != dep.version]
    if stale:
        raise PreflightError(f"missing or stale dependencies: {', '.join(stale)}")
    documents = {}
    for node in plan.nodes:
        if isinstance(node, ToolNode) and node.tool not in runtime.tools:
            raise PreflightError(f"missing tool implementation: {node.tool}")
        if isinstance(node, ModelNode) and node.inference.provider not in runtime.providers:
            raise PreflightError(f"missing provider: {node.inference.provider}")
        try:
            documents[node.id] = tuple(runtime.contexts[ref.name] for ref in node.context)
        except KeyError as error:
            raise PreflightError(f"missing selected context: {error.args[0]}") from error
    size = sum(len(doc.encode("utf-8")) for group in documents.values() for doc in group)
    if size > plan.limits.max_context_bytes:
        raise PreflightError("plan context byte limit exceeded")
    return documents


def _prepare(
    plan: Plan,
    inputs: Mapping[str, JsonValue],
    runtime: Runtime,
    evidence: Mapping[str, str] | None = None,
) -> _PreparedRun:
    start = perf_counter()
    plan = Plan.model_validate_json(plan.model_dump_json())
    inputs = json.loads(canonical(dict(inputs)))
    documents = _preflight(plan, inputs, runtime)
    if plan.workload and not plan.workload.accepts(inputs):
        raise PreflightError("workload shift outside revision eligibility")
    if evidence is not None:
        for name, fingerprint in _context_digests(runtime, _context_names(plan)).items():
            if name not in evidence:
                raise PreflightError(f"approval lacks context evidence: {name}")
            if evidence[name] != fingerprint:
                raise PreflightError(f"context content differs from approval: {name}")
    return _PreparedRun(plan, dict(inputs), runtime, documents, start)


def execute_candidate(plan: Plan, inputs: Mapping[str, JsonValue], runtime: Runtime) -> RunResult:
    """Execute a candidate for trusted local evaluation without requiring registry approval."""
    return _execute(_prepare(plan, inputs, _snapshot(runtime)))


def _execute(prepared: _PreparedRun) -> RunResult:
    plan, inputs, runtime = prepared.plan, prepared.inputs, prepared.runtime
    documents = prepared.documents
    pure = {spec.name for spec in plan.tools if spec.pure}
    graph = plan.graph()
    state = ExecutionState(plan)
    results: dict[str, StepResult] = {}
    cache: dict[str, Future[StepResult]] = {}
    cache_lock = Lock()

    def dispatch(node: Node, arguments: dict[str, JsonValue]) -> StepResult:
        attrs: dict[str, AttributeValue] = {
            "agentplan.node.id": node.id,
            "agentplan.node.predecessors": tuple(sorted(graph.predecessors(node.id))),
            "agentplan.context.bytes": sum(len(doc.encode()) for doc in documents[node.id]),
            "agentplan.context.duplicate_bytes": sum(
                len(doc.encode())
                for index, doc in enumerate(documents[node.id])
                if node.context[index].name in {ref.name for ref in node.context[:index]}
            ),
        }
        operation: dict[str, Any]
        if isinstance(node, ToolNode):
            attrs.update({"openinference.span.kind": "TOOL", "tool.name": node.tool})
            operation = {"tool": node.tool}
        else:
            config = node.inference
            attrs.update(
                {
                    "openinference.span.kind": "LLM",
                    "gen_ai.request.model": config.model,
                    "gen_ai.provider.name": config.provider,
                }
            )
            operation = {"inference": config.model_dump(mode="json")}
        context = documents[node.id]
        with tracer.start_as_current_span(
            node.kind, attributes=attrs, record_exception=False, set_status_on_exception=False
        ) as span:
            pending: Future[StepResult] | None = None
            if node.cache:
                key = canonical([operation, arguments, context])
                with cache_lock:
                    existing = cache.get(key)
                    if existing is None:
                        pending = cache[key] = Future()
                if existing is not None:
                    span.set_attribute("agentplan.cache_hit", True)
                    return StepResult(value=existing.result().value, cache_hit=True)
            try:
                if isinstance(node, ToolNode):
                    value = runtime.tools[node.tool](arguments, context)
                    result = StepResult(value=json.loads(canonical(value)))
                else:
                    config = node.inference
                    payload = canonical({"arguments": arguments, "context": context})
                    provider = runtime.providers[config.provider]
                    count = provider.count_input(config, payload)
                    if type(count) is not int or not 0 <= count <= config.max_input_tokens:
                        raise ExecutionError(f"{node.id} exceeded its input token limit")
                    response = provider.generate(config, payload, count)
                    if (
                        response.usage.input_tokens > config.max_input_tokens
                        or response.usage.output_tokens > config.max_output_tokens
                    ):
                        raise ExecutionError(f"{node.id} exceeded its reported token limits")
                    result = StepResult(value=response.value, usage=response.usage)
                    span.set_attribute("gen_ai.usage.input_tokens", response.usage.input_tokens)
                    span.set_attribute("gen_ai.usage.output_tokens", response.usage.output_tokens)
                    span.set_attribute("agentplan.cost.estimated_usd", response.usage.cost_usd)
            except BaseException as error:
                span.set_status(trace.StatusCode.ERROR)
                if pending is not None:
                    pending.set_exception(error)
                raise
            if pending is not None:
                pending.set_result(result)
            return result

    with (
        tracer.start_as_current_span(
            "agentplan.run",
            attributes={"agentplan.plan.name": plan.name, "agentplan.plan.version": plan.version},
            record_exception=False,
            set_status_on_exception=False,
        ) as span,
        ThreadPoolExecutor(max_workers=min(len(plan.nodes), plan.parallelism)) as pool,
    ):
        parent_context = trace.set_span_in_context(span)
        while len(results) < len(plan.nodes):
            batch = state.next_batch(plan.nodes, pure)

            def run_node(node: Node, arguments: dict[str, JsonValue]) -> StepResult:
                # Start worker spans under the run span rather than a new trace.
                with trace.use_span(
                    trace.get_current_span(parent_context),
                    end_on_exit=False,
                    record_exception=False,
                    set_status_on_exception=False,
                ):
                    return dispatch(node, arguments)

            submitted = {}
            for node in batch:
                state.start(node.id)
                arguments = {}
                for name, binding in node.bindings.items():
                    value = binding.value
                    if binding.ref is not None:
                        if binding.source == "input":
                            value = inputs[binding.ref]
                        else:
                            value = results[binding.ref].value
                    arguments[name] = value
                submitted[node.id] = pool.submit(run_node, node, json.loads(canonical(arguments)))
            for node_id, future in submitted.items():
                try:
                    results[node_id] = future.result()
                    state.complete(node_id)
                except Exception as error:
                    span.set_status(trace.StatusCode.ERROR)
                    raise ExecutionError(
                        f"operation {node_id} failed ({type(error).__name__})"
                    ) from error

    usage = [step.usage for step in results.values() if step.usage is not None]
    return RunResult(
        plan=plan.ref,
        output=results[plan.output].value,
        latency_ms=(perf_counter() - prepared.started) * 1000,
        cost_usd=sum(item.cost_usd for item in usage),
        input_tokens=sum(item.input_tokens for item in usage),
        output_tokens=sum(item.output_tokens for item in usage),
        steps=len(results),
        cache_hits=sum(step.cache_hit for step in results.values()),
    )

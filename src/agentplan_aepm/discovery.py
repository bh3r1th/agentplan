"""Read observed execution topology from OTLP JSON and OpenInference spans."""

import re
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import Field

from agentplan_aepm.ir import (
    Artifact,
    ControlEdge,
    Inference,
    Limits,
    ModelNode,
    Name,
    Node,
    Plan,
    ToolNode,
    ToolSpec,
)


class Observation(Artifact):
    span_id: str
    parent_span_id: str | None = None
    node: Name
    kind: Literal["tool", "model"]
    operation: str
    predecessors: tuple[Name, ...] | None = None
    elapsed_ms: float | None = Field(default=None, ge=0)
    context_bytes: int | None = Field(default=None, ge=0)
    duplicate_context_bytes: int | None = Field(default=None, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0)


class Discovery(Artifact):
    plan: Plan
    trace_id: str
    observations: tuple[Observation, ...]
    edge_source: str = "inferred_order"
    wall_ms: float | None = None
    warnings: tuple[str, ...] = ()


def _otlp_value(value: dict[str, Any]) -> Any:
    if "arrayValue" in value:
        return [_otlp_value(item) for item in value["arrayValue"].get("values", ())]
    if "intValue" in value:
        return int(value["intValue"])
    return next(iter(value.values()), None)


def _attributes(span: dict) -> dict:
    fields = span.get("attributes", {})
    if isinstance(fields, dict):
        return fields
    if not isinstance(fields, list):
        raise ValueError("span attributes must be an object or an OTLP key-value array")
    result = {}
    for item in fields:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("key"), str)
            or not isinstance(item.get("value"), dict)
        ):
            raise ValueError("invalid OTLP span attribute")
        key = item["key"]
        if key in result:
            raise ValueError("ambiguous trace repeats a span attribute")
        result[key] = _otlp_value(item["value"])
    return result


def _flatten(export: object) -> list[dict]:
    if isinstance(export, list):
        spans = export
    elif isinstance(export, dict) and "spans" in export:
        spans = export["spans"]
    elif isinstance(export, dict):
        spans = [
            span
            for resource in export.get("resourceSpans", ())
            for scope in resource.get("scopeSpans", ())
            for span in scope.get("spans", ())
        ]
    else:
        raise ValueError("expected a trace export object or a flat list of spans")
    if not isinstance(spans, list) or any(not isinstance(span, dict) for span in spans):
        raise ValueError("trace export must contain a list of span objects")
    return spans


def _identity(span: dict, camel: str, snake: str) -> str | None:
    value = span.get(camel) or span.get(snake) or span.get("context", {}).get(snake)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{snake} must be a string")
    return value


def _timestamp(span: dict, event: str) -> int | None:
    raw = span.get(f"{event}TimeUnixNano", span.get(f"{event}_time_unix_nano"))
    if raw is not None:
        return int(raw)
    iso = span.get(f"{event}_time")
    if iso:
        timestamp = datetime.fromisoformat(iso)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        epoch = timestamp - datetime(1970, 1, 1, tzinfo=UTC)
        return ((epoch.days * 86400 + epoch.seconds) * 1_000_000 + epoch.microseconds) * 1_000
    return None


def _elapsed(start: int | None, end: int | None) -> float | None:
    if start is None or end is None:
        return None
    if end < start:
        raise ValueError("trace span ended before it started")
    return (end - start) / 1e6


def _name(value: object) -> str:
    return re.sub(r"[^a-zA-Z0-9_.:/-]", "_", str(value)) or "unknown"


def _observation(span: dict, index: int) -> tuple[Observation, str | None] | None:
    attrs = _attributes(span)
    kind = str(attrs.get("openinference.span.kind", "")).upper()
    tool = attrs.get("tool.name") or attrs.get("gen_ai.tool.name")
    model = attrs.get("llm.model_name") or attrs.get("gen_ai.request.model")
    provider = None
    role: Literal["tool", "model"]
    if (tool or kind in {"TOOL", "RETRIEVER"}) and (model or kind == "LLM"):
        raise ValueError("ambiguous trace operation contains tool and model identities")
    if kind in {"TOOL", "RETRIEVER"} or tool:
        role, operation = "tool", _name(tool or span.get("name", "unknown"))
    elif kind == "LLM" or model:
        role, operation = "model", _name(model or "unknown")
        provider = _name(
            attrs.get("gen_ai.provider.name") or attrs.get("llm.provider") or "unknown"
        )
    else:
        return None
    node_id = attrs.get("agentplan.node.id")
    if node_id:
        raw_operation = (tool or span.get("name")) if role == "tool" else model
        raw_provider = attrs.get("gen_ai.provider.name") or attrs.get("llm.provider")
        if raw_operation != operation or (role == "model" and raw_provider != provider):
            raise ValueError("instrumented span lacks an exact operation or provider identity")
    elif provider is not None:
        provider = provider.replace("/", "_")
    parents = attrs.get("agentplan.node.predecessors")
    if parents is not None:
        if not isinstance(parents, (list, tuple)) or any(not isinstance(p, str) for p in parents):
            raise ValueError("trace predecessors must be an array of node IDs")
        if len(set(parents)) != len(parents):
            raise ValueError("ambiguous trace repeats a predecessor ID")
    return Observation(
        span_id=_identity(span, "spanId", "span_id") or f"span-{index}",
        parent_span_id=_identity(span, "parentSpanId", "parent_span_id") or span.get("parent_id"),
        node=node_id or f"span-{index}",
        kind=role,
        operation=operation,
        predecessors=tuple(parents) if parents is not None and node_id else None,
        elapsed_ms=_elapsed(_timestamp(span, "start"), _timestamp(span, "end")),
        context_bytes=attrs.get("agentplan.context.bytes"),
        duplicate_context_bytes=attrs.get("agentplan.context.duplicate_bytes"),
        input_tokens=attrs.get("gen_ai.usage.input_tokens"),
        output_tokens=attrs.get("gen_ai.usage.output_tokens"),
        estimated_cost_usd=attrs.get("agentplan.cost.estimated_usd"),
    ), provider


def discover(
    export: object, name: str, trace_id: str | None = None, replay: Plan | None = None
) -> Discovery:
    spans = _flatten(export)
    trace_ids = {_identity(span, "traceId", "trace_id") for span in spans}
    if trace_id is None and len(trace_ids) != 1:
        raise ValueError("select exactly one trace with --trace-id")
    selected = trace_id or next(iter(trace_ids))
    if not selected:
        raise ValueError("trace spans must have a trace ID")
    spans = sorted(
        (span for span in spans if _identity(span, "traceId", "trace_id") == selected),
        key=lambda span: _timestamp(span, "start") or 0,
    )
    span_ids: set[str] = set()
    missing_parent = False
    for span in spans:
        span_id = _identity(span, "spanId", "span_id")
        if span_id is not None:
            if span_id in span_ids:
                raise ValueError("ambiguous trace repeats a span ID")
            span_ids.add(span_id)
    captured: list[tuple[Observation, str | None, dict[str, Any]]] = []
    roots = []
    warnings = []
    incomplete = False
    unbound = False
    for span in spans:
        parent_id = _identity(span, "parentSpanId", "parent_span_id") or span.get("parent_id")
        if parent_id and parent_id not in span_ids:
            missing_parent = True
        if span.get("name") == "agentplan.run":
            roots.append(span)
        attrs = _attributes(span)
        observed = _observation(span, len(captured) + 1)
        tagged = bool(attrs.get("agentplan.node.id"))
        if observed is None:
            if tagged or str(attrs.get("openinference.span.kind", "")).upper() in {
                "EMBEDDING",
                "RERANKER",
                "GUARDRAIL",
                "EVALUATOR",
            }:
                warnings.append("Unsupported operation omitted from the inspection graph.")
                unbound = True
            continue
        if not tagged:
            unbound = True
            if replay is not None:
                continue
        if observed[0].elapsed_ms is None or not _identity(span, "spanId", "span_id"):
            incomplete = True
        captured.append((*observed, span))
    if missing_parent or incomplete:
        warnings.append("Trace is incomplete. Some span IDs, parents or timestamps are missing.")
    if replay is not None and unbound:
        raise ValueError("replay contains an unsupported or unbound operation")
    if replay is not None and (missing_parent or incomplete):
        raise ValueError("replay requires complete span IDs, parents and timestamps")
    if not captured:
        raise ValueError("no tool or model spans in selected trace")
    observations = tuple(observation for observation, _, _ in captured)
    explicit = all(obs.predecessors is not None for obs in observations)
    if not explicit:
        warnings.append("Predecessor evidence is incomplete. Chronological edges are illustrative.")
    wall_ms = None
    if len(roots) == 1:
        wall_ms = _elapsed(_timestamp(roots[0], "start"), _timestamp(roots[0], "end"))

    if replay is not None:
        if not explicit or not replay.executable:
            raise ValueError("replay requires complete instrumented edges and an executable plan")
        if len(roots) > 1 or any(
            span.get("status", {}).get("status_code", span.get("status", {}).get("code"))
            in ("ERROR", "STATUS_CODE_ERROR", 2)
            for span in spans
        ):
            raise ValueError("replay requires one successful observed execution")
        expected = {
            node.id: ("tool", node.tool, None)
            if isinstance(node, ToolNode)
            else ("model", node.inference.model, node.inference.provider)
            for node in replay.nodes
        }
        actual = {obs.node: (obs.kind, obs.operation, provider) for obs, provider, _ in captured}
        if len(actual) != len(captured) or actual != expected:
            raise ValueError("selected trace operations do not match the replay plan")
        graph = replay.graph()
        intervals = {
            obs.node: (_timestamp(span, "start"), _timestamp(span, "end"))
            for obs, _, span in captured
        }
        for obs in observations:
            assert obs.predecessors is not None
            if set(obs.predecessors) != set(graph.predecessors(obs.node)):
                raise ValueError("observed dependency edges do not match the replay plan")
            for parent in obs.predecessors:
                end = intervals[parent][1]
                start = intervals[obs.node][0]
                if end is not None and start is not None and end > start:
                    raise ValueError("observed dispatch preceded dependency completion")
        return Discovery(
            trace_id=selected,
            plan=replay,
            observations=observations,
            edge_source="instrumented",
            wall_ms=wall_ms,
        )

    nodes: list[Node] = []
    tools: set[str] = set()
    models: set[str] = set()
    for index, (obs, provider, _) in enumerate(captured, start=1):
        node_id = obs.node if explicit else f"span-{index}"
        parents = obs.predecessors if explicit else ((nodes[-1].id,) if nodes else ())
        assert parents is not None
        after = tuple(ControlEdge(node=parent) for parent in parents)
        if obs.kind == "tool":
            nodes.append(ToolNode(id=node_id, tool=obs.operation, after=after))
            tools.add(obs.operation)
        else:
            assert provider is not None
            inference = Inference(
                provider=provider, model=obs.operation, prompt_id=node_id, system_prompt=""
            )
            nodes.append(ModelNode(id=node_id, inference=inference, after=after))
            models.add(inference.model_id)
    return Discovery(
        trace_id=selected,
        plan=Plan(
            name=name,
            nodes=tuple(nodes),
            output=nodes[-1].id,
            tools=tuple(ToolSpec(name=tool, version="unknown") for tool in sorted(tools)),
            limits=Limits(
                permitted_tools=frozenset(tools),
                permitted_models=frozenset(models),
                max_nodes=len(nodes),
            ),
            coverage_complete=False,
            executable=False,
        ),
        observations=observations,
        edge_source="instrumented" if explicit else "inferred_order",
        wall_ms=wall_ms,
        warnings=tuple(
            dict.fromkeys(
                [
                    *warnings,
                    "Verify data bindings, operation contracts and dependency versions before execution.",
                ]
            )
        ),
    )

"""Paired benchmark evaluation and explicit promotion gates."""

from collections.abc import Callable, Sequence
from math import ceil, isfinite
from statistics import mean
from time import time_ns
from typing import Annotated

import networkx as nx
from pydantic import Field, JsonValue

from agentplan_aepm.ir import (
    Artifact,
    Binding,
    ContextRef,
    ModelNode,
    Node,
    Plan,
    PlanRef,
    ToolNode,
    canonical,
    digest,
)
from agentplan_aepm.runtime import (
    ExecutionState,
    Runtime,
    _context_digests,
    _context_names,
    _snapshot,
    execute_candidate,
)

Score = Annotated[float, Field(ge=0, le=1)]
Nonnegative = Annotated[float, Field(ge=0)]
Scorer = Callable[[JsonValue, JsonValue], float]


class Case(Artifact):
    id: str = Field(min_length=1)
    inputs: dict[str, JsonValue]
    expected: JsonValue


class Gates(Artifact):
    min_quality: Score = 1
    max_case_quality_drop: Score = 0
    max_p95_ms: Nonnegative | None = None
    max_mean_cost_usd: Nonnegative | None = None
    max_p95_ratio: Nonnegative | None = None
    max_mean_cost_ratio: Nonnegative | None = None


class Metrics(Artifact):
    samples: int = Field(ge=1)
    mean_quality: Score
    p95_ms: Nonnegative
    mean_cost_usd: Nonnegative
    mean_input_tokens: Nonnegative
    mean_output_tokens: Nonnegative


class Sample(Artifact):
    case: str
    repeat: int = Field(ge=0)
    quality: Score
    latency_ms: Nonnegative
    cost_usd: Nonnegative
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)


class Report(Artifact):
    baseline: PlanRef
    baseline_digest: str
    candidate: PlanRef
    candidate_digest: str
    suite_digest: str
    scorer_id: str
    gates: Gates
    expected_samples: int
    baseline_metrics: Metrics | None
    candidate_metrics: Metrics | None
    baseline_samples: tuple[Sample, ...]
    candidate_samples: tuple[Sample, ...]
    violations: tuple[str, ...]
    case_inputs: dict[str, str] = Field(default_factory=dict)
    runtime_versions: dict[str, str] = Field(default_factory=dict)
    context_digests: dict[str, str] = Field(default_factory=dict)
    validation_started_ns: int = Field(default=0, ge=0)

    @property
    def passed(self) -> bool:
        if self.violations or self.expected_samples < 1:
            return False
        baseline = {(sample.case, sample.repeat): sample for sample in self.baseline_samples}
        candidate = {(sample.case, sample.repeat): sample for sample in self.candidate_samples}
        if not (
            baseline.keys() == candidate.keys()
            and len(baseline) == len(self.baseline_samples) == self.expected_samples
            and len(candidate) == len(self.candidate_samples) == self.expected_samples
        ):
            return False
        if self.case_inputs and set(self.case_inputs) != {case for case, _ in baseline}:
            return False
        baseline_metrics = summarize(self.baseline_samples)
        candidate_metrics = summarize(self.candidate_samples)
        return (
            baseline_metrics is not None
            and candidate_metrics is not None
            and baseline_metrics == self.baseline_metrics
            and candidate_metrics == self.candidate_metrics
            and not _threshold_violations(baseline_metrics, candidate_metrics, self.gates)
            and all(
                baseline[key].quality - sample.quality <= self.gates.max_case_quality_drop
                for key, sample in candidate.items()
            )
        )


def _dataflow_violations(baseline: Plan, candidate: Plan, revalidated: frozenset[str]) -> list[str]:
    """Compare logical operations and prove aliases of removed reusable calls."""
    old_nodes = {node.id: node for node in baseline.nodes}
    new_nodes = {node.id: node for node in candidate.nodes}
    old_tools = {tool.name: tool for tool in baseline.tools}
    new_tools = {tool.name: tool for tool in candidate.tools}
    old_versions = {dep.key: dep.version for dep in baseline.dependencies}
    new_versions = {dep.key: dep.version for dep in candidate.dependencies}
    aliases: dict[str, frozenset[str]] = {}
    violations: list[str] = []

    def changed(key: str) -> bool:
        return (
            key in revalidated
            and key in new_versions
            and old_versions.get(key) != new_versions[key]
        )

    def binding_matches(expected: Binding, observed: Binding) -> bool:
        if expected.source == "node" and expected.ref is not None:
            return observed.source == "node" and observed.ref in aliases.get(
                expected.ref, frozenset((expected.ref,))
            )
        return expected == observed

    def bindings_match(old: Node, new: Node) -> bool:
        return old.bindings.keys() == new.bindings.keys() and all(
            binding_matches(bind, new.bindings[name]) for name, bind in old.bindings.items()
        )

    def renamed_arguments_match(old: ToolNode, new: ToolNode) -> bool:
        if len(old.bindings) != len(new.bindings):
            return False
        candidates = [
            {name for name, bind in new.bindings.items() if binding_matches(expected, bind)}
            for expected in old.bindings.values()
        ]
        used: set[str] = set()
        for options in sorted(candidates, key=len):
            remaining = options - used
            if not remaining:
                return False
            used.add(min(remaining))
        return True

    for node_id in nx.topological_sort(baseline.graph()):
        node = old_nodes[node_id]
        target = new_nodes.get(node_id)
        if target is None:
            equivalents: frozenset[str] = frozenset()
            if isinstance(node, ToolNode):
                old_tool = old_tools[node.tool]
                new_tool = new_tools.get(node.tool)
                reduced = tuple(
                    ContextRef(name=name)
                    for name in dict.fromkeys(ref.name for ref in node.context if not ref.optional)
                )
                if new_tool is not None and old_tool.reusable and new_tool.reusable:
                    equivalents = frozenset(
                        other.id
                        for other in candidate.nodes
                        if isinstance(other, ToolNode)
                        and other.tool == node.tool
                        and bindings_match(node, other)
                        and other.context in (node.context, reduced)
                    )
            if not equivalents:
                violations.append(f"required operation removed: {node_id}")
            else:
                aliases[node_id] = equivalents
            continue
        aliases[node_id] = frozenset((target.id,))
        same_bindings = bindings_match(node, target)
        if isinstance(node, ToolNode) and isinstance(target, ToolNode) and node.tool == target.tool:
            if changed(f"tool:{node.tool}"):
                # An explicit, revalidated schema change may rename an argument.
                same_bindings |= renamed_arguments_match(node, target)
        elif isinstance(node, ModelNode) and isinstance(target, ModelNode):
            old, new = node.inference, target.inference
            if new.reusable and (
                not old.reusable
                or old.model_id != new.model_id
                or old.temperature != new.temperature
            ):
                violations.append(f"model reuse contract relaxed: {node_id}")
            if old.prompt_id != new.prompt_id or (
                old.system_prompt != new.system_prompt and not changed(f"prompt:{old.prompt_id}")
            ):
                violations.append(f"required prompt changed: {node_id}")
            if (
                new.max_input_tokens > old.max_input_tokens
                or new.max_output_tokens > old.max_output_tokens
            ):
                violations.append(f"operation token limit expanded: {node_id}")
        else:
            violations.append(f"required operation changed: {node_id}")
        if not same_bindings:
            violations.append(f"required data binding changed: {node_id}")

    if candidate.output not in aliases.get(baseline.output, frozenset()):
        violations.append("required output changed")
    return violations


def _effect_order(plan: Plan) -> tuple[str, ...]:
    """Project actual scheduler order onto observable tools."""
    pure = {spec.name for spec in plan.tools if spec.pure}
    state = ExecutionState(plan)
    effects = []
    remaining = len(plan.nodes)
    while remaining:
        batch = state.next_batch(plan.nodes, pure)
        for node in batch:
            state.start(node.id)
            if isinstance(node, ToolNode) and node.tool not in pure:
                effects.append(node.id)
        for node in batch:
            state.complete(node.id)
        remaining -= len(batch)
    return tuple(effects)


def policy_violations(
    baseline: Plan, candidate: Plan, *, revalidated: frozenset[str] = frozenset()
) -> list[str]:
    violations = []
    if set(candidate.inputs) != set(baseline.inputs):
        violations.append("input contract changed")
    if not candidate.limits.permitted_tools <= baseline.limits.permitted_tools:
        violations.append("tool permissions expanded")
    if not candidate.limits.permitted_models <= baseline.limits.permitted_models:
        violations.append("model permissions expanded")

    before_specs = {spec.name: spec for spec in baseline.tools}
    after_specs = {spec.name: spec for spec in candidate.tools}
    for tool in sorted(before_specs.keys() & after_specs.keys()):
        before, after = before_specs[tool], after_specs[tool]
        if (after.pure and not before.pure) or (after.reusable and not before.reusable):
            violations.append(f"tool safety contract relaxed: {tool}")

    def effectful(plan: Plan) -> tuple[ToolNode, ...]:
        pure = {spec.name for spec in plan.tools if spec.pure}
        return tuple(
            node for node in plan.nodes if isinstance(node, ToolNode) and node.tool not in pure
        )

    baseline_effects = effectful(baseline)
    if baseline_effects != effectful(candidate):
        violations.append("effectful operations changed")
    elif baseline_effects and _effect_order(baseline) != _effect_order(candidate):
        violations.append("effectful operation order changed")
    graph = candidate.graph()
    for node in baseline.nodes:
        for edge in node.after:
            if not edge.relaxable and (
                node.id not in graph
                or edge.node not in graph
                or not nx.has_path(graph, edge.node, node.id)
            ):
                violations.append(f"mandatory ordering removed: {edge.node} -> {node.id}")

    def required_context(plan: Plan) -> dict[str, set[str]]:
        return {
            node.id: {ref.name for ref in node.context if not ref.optional} for node in plan.nodes
        }

    baseline_context = required_context(baseline)
    candidate_context = required_context(candidate)
    if set().union(*baseline_context.values()) - set().union(*candidate_context.values()):
        violations.append("mandatory context removed")
    for node_id in sorted(baseline_context.keys() & candidate_context.keys()):
        if baseline_context[node_id] - candidate_context[node_id]:
            violations.append(f"mandatory context removed from {node_id}")
    for key in (
        "max_nodes",
        "max_parallel",
        "max_context_bytes",
        "max_input_tokens_per_call",
        "max_output_tokens_per_call",
    ):
        if getattr(candidate.limits, key) > getattr(baseline.limits, key):
            violations.append(f"mandatory limit expanded: {key}")
    violations.extend(_dataflow_violations(baseline, candidate, revalidated))
    return violations


def exact_match(actual: JsonValue, expected: JsonValue) -> float:
    return float(canonical(actual) == canonical(expected))


def summarize(samples: Sequence[Sample]) -> Metrics | None:
    if not samples:
        return None
    latency = sorted(sample.latency_ms for sample in samples)
    return Metrics(
        samples=len(samples),
        mean_quality=mean(sample.quality for sample in samples),
        p95_ms=latency[ceil(0.95 * len(latency)) - 1],
        mean_cost_usd=mean(sample.cost_usd for sample in samples),
        mean_input_tokens=mean(sample.input_tokens for sample in samples),
        mean_output_tokens=mean(sample.output_tokens for sample in samples),
    )


def _threshold_violations(baseline: Metrics, candidate: Metrics, gates: Gates) -> list[str]:
    violations = []
    if candidate.mean_quality < gates.min_quality:
        violations.append("candidate mean quality below threshold")
    thresholds = (
        ("p95 latency", candidate.p95_ms, gates.max_p95_ms),
        ("mean cost", candidate.mean_cost_usd, gates.max_mean_cost_usd),
        (
            "relative p95 latency",
            candidate.p95_ms,
            baseline.p95_ms * gates.max_p95_ratio if gates.max_p95_ratio is not None else None,
        ),
        (
            "relative mean cost",
            candidate.mean_cost_usd,
            baseline.mean_cost_usd * gates.max_mean_cost_ratio
            if gates.max_mean_cost_ratio is not None
            else None,
        ),
    )
    violations.extend(
        f"{label} above threshold"
        for label, value, cap in thresholds
        if cap is not None and value > cap
    )
    return violations


def _fallback_passes(primary: Report, fallback: Report) -> bool:
    """Check alternate outcomes against the requested revision's original gates."""
    if (
        not primary.passed
        or not fallback.passed
        or primary.suite_digest != fallback.suite_digest
        or primary.scorer_id != fallback.scorer_id
        or primary.baseline_metrics is None
        or fallback.candidate_metrics is None
    ):
        return False
    baseline = {(s.case, s.repeat): s.quality for s in primary.baseline_samples}
    replacement = {(s.case, s.repeat): s.quality for s in fallback.candidate_samples}
    return (
        baseline.keys() == replacement.keys()
        and not _threshold_violations(
            primary.baseline_metrics, fallback.candidate_metrics, primary.gates
        )
        and all(
            baseline[key] - quality <= primary.gates.max_case_quality_drop
            for key, quality in replacement.items()
        )
    )


def select_best(reports: Sequence[Report]) -> Report:
    """Select among comparable passing runs by cost, then latency, then token consumption."""
    if not reports:
        raise ValueError("selection requires candidate reports")
    reference = reports[0]
    contexts: dict[str, str] = {}
    for report in reports:
        if (
            report.baseline_digest != reference.baseline_digest
            or report.suite_digest != reference.suite_digest
            or report.gates != reference.gates
            or report.scorer_id != reference.scorer_id
            or report.expected_samples != reference.expected_samples
            or report.runtime_versions != reference.runtime_versions
            or any(
                contexts.get(name, value) != value for name, value in report.context_digests.items()
            )
        ):
            raise ValueError(
                "candidate reports must share a baseline, fixture suite and evaluation policy"
            )
        contexts.update(report.context_digests)
    passing = [report for report in reports if report.passed]
    if not passing:
        raise ValueError("no candidate passed the validation gates")

    def rank(report: Report) -> tuple:
        metrics = report.candidate_metrics
        assert metrics is not None
        return (
            metrics.mean_cost_usd,
            metrics.p95_ms,
            metrics.mean_input_tokens + metrics.mean_output_tokens,
            report.candidate.name,
            report.candidate.version,
        )

    return min(passing, key=rank)


def validate(
    baseline: Plan,
    candidate: Plan,
    cases: tuple[Case, ...],
    runtime: Runtime,
    gates: Gates | None = None,
    repeats: int = 1,
    scorer: Scorer = exact_match,
    scorer_id: str = "exact-json-v1",
) -> Report:
    if not cases or repeats < 1 or len({case.id for case in cases}) != len(cases):
        raise ValueError("validation needs unique fixture cases and at least one repetition")
    started_ns = time_ns()
    baseline = Plan.model_validate_json(baseline.model_dump_json())
    candidate = Plan.model_validate_json(candidate.model_dump_json())
    gates = gates or Gates()
    cases = tuple(case.model_copy(deep=True) for case in cases)
    runtime = _snapshot(runtime)
    context_digests = _context_digests(
        runtime, _context_names(baseline) | _context_names(candidate)
    )
    violations = policy_violations(baseline, candidate)
    baseline_samples: list[Sample] = []
    candidate_samples: list[Sample] = []
    pairs = ((baseline, baseline_samples, "baseline"), (candidate, candidate_samples, "candidate"))
    if not violations:
        for repeat in range(repeats):
            for index, case in enumerate(cases):
                scores = {}
                for plan, samples, label in pairs if (repeat + index) % 2 == 0 else pairs[::-1]:
                    try:
                        result = execute_candidate(plan, case.inputs, runtime)
                        # Scoring is outside the measured execution window.
                        quality = scorer(result.output, case.model_copy(deep=True).expected)
                        if not isfinite(quality) or not 0 <= quality <= 1:
                            raise ValueError("quality score must be finite and between 0 and 1")
                        samples.append(
                            Sample(
                                case=case.id,
                                repeat=repeat,
                                quality=quality,
                                latency_ms=result.latency_ms,
                                cost_usd=result.cost_usd,
                                input_tokens=result.input_tokens,
                                output_tokens=result.output_tokens,
                            )
                        )
                        scores[label] = quality
                    except Exception as error:
                        detail = str(error) if isinstance(error, (ValueError, RuntimeError)) else ""
                        violations.append(
                            f"{label} case {case.id} failed: {type(error).__name__} {detail}".strip()
                        )
                if (
                    len(scores) == 2
                    and scores["baseline"] - scores["candidate"] > gates.max_case_quality_drop
                ):
                    violations.append(
                        f"quality regression on case {case.id}, repetition {repeat + 1}"
                    )
    baseline_metrics = summarize(baseline_samples)
    candidate_metrics = summarize(candidate_samples)
    if baseline_metrics is not None and candidate_metrics is not None:
        violations.extend(_threshold_violations(baseline_metrics, candidate_metrics, gates))
    return Report(
        baseline=baseline.ref,
        baseline_digest=baseline.fingerprint,
        candidate=candidate.ref,
        candidate_digest=candidate.fingerprint,
        suite_digest=digest([case.model_dump(mode="json") for case in cases]),
        scorer_id=scorer_id,
        gates=gates,
        expected_samples=len(cases) * repeats,
        baseline_metrics=baseline_metrics,
        candidate_metrics=candidate_metrics,
        baseline_samples=tuple(baseline_samples),
        candidate_samples=tuple(candidate_samples),
        violations=tuple(violations),
        case_inputs={case.id: digest(case.inputs) for case in cases},
        runtime_versions=dict(runtime.versions),
        context_digests=context_digests,
        validation_started_ns=started_ns,
    )

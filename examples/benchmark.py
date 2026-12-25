"""Run the historical-trace-to-requalification workflow with an offline policy agent."""

import argparse
import json
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import mean
from time import perf_counter

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import TypeAdapter

from agentplan_aepm.cli import comparison
from agentplan_aepm.compiler import Task, compile_task
from agentplan_aepm.discovery import discover
from agentplan_aepm.ir import Plan
from agentplan_aepm.optimize import ModelAlternative, optimize
from agentplan_aepm.registry import Registry, detect_changes, refresh
from agentplan_aepm.runtime import ExecutionError, ExecutionState, PreflightError, Runtime
from agentplan_aepm.validation import Case, Gates, Report, select_best, validate
from examples.policy_agent import POLICY, historical_expense, runtime

FIXTURES = Path(__file__).with_name("fixtures")


def capture(plan: Plan, cases: tuple[Case, ...], config: Runtime) -> dict:
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("examples.historical-expense")
    try:
        inference = next(node.inference for node in plan.nodes if node.kind == "model")
        for case in cases:
            if historical_expense(case.inputs, config, inference, tracer) != case.expected:
                raise RuntimeError(f"historical agent failed fixture {case.id}")
        return {"spans": [json.loads(span.to_json()) for span in exporter.get_finished_spans()]}
    finally:
        provider.shutdown()


def inspect_history(export: dict, contract: Plan) -> tuple[Plan, dict]:
    trace_ids = sorted({span["context"]["trace_id"] for span in export["spans"]})
    history = [discover(export, contract.name, trace_id=trace_id) for trace_id in trace_ids]
    checked = [
        discover(export, contract.name, trace_id=trace_id, replay=contract)
        for trace_id in trace_ids
    ]
    topology = history[0].plan
    observations = [obs for trace in history for obs in trace.observations]
    tool_counts = Counter(obs.operation for obs in observations if obs.kind == "tool")
    repeated = {
        tool: count / len(history) for tool, count in tool_counts.items() if count > len(history)
    }
    relaxable_edges = [
        [edge.node, node.id] for node in contract.nodes for edge in node.after if edge.relaxable
    ]
    return checked[0].plan, {
        "traces": len(history),
        "trace_ids": trace_ids,
        "edge_source": history[0].edge_source,
        "observed_edges": sorted(topology.graph().edges),
        "mean_historical_wall_ms": mean(trace.wall_ms for trace in history),
        "mean_tool_calls_per_trace": sum(tool_counts.values()) / len(history),
        "repeated_tool_calls_per_trace": repeated,
        "mean_repeated_tool_span_ms": sum(
            obs.elapsed_ms
            for obs in observations
            if obs.operation in repeated and obs.kind == "tool"
        )
        / len(history),
        "relaxable_control_edges": relaxable_edges,
        "mean_context_bytes": sum(obs.context_bytes or 0 for obs in observations) / len(history),
        "mean_duplicate_context_bytes": sum(
            obs.duplicate_context_bytes or 0 for obs in observations
        )
        / len(history),
        "mean_input_tokens": sum(obs.input_tokens or 0 for obs in observations) / len(history),
        "mean_output_tokens": sum(obs.output_tokens or 0 for obs in observations) / len(history),
        "estimated_mean_cost_usd": sum(obs.estimated_cost_usd or 0 for obs in observations)
        / len(history),
    }


@dataclass(frozen=True)
class Deployment:
    baseline: Plan
    approved: Plan
    cases: tuple[Case, ...]


def travel_workflow(plan: Plan, cases: tuple[Case, ...]) -> tuple[Plan, tuple[Case, ...]]:
    data = plan.model_dump()
    data["name"] = "travel-expense"
    for dep in data["dependencies"]:
        if dep["kind"] == "context" and dep["name"] == "expense-policy":
            dep["name"] = "travel-policy"
    for node in data["nodes"]:
        for ref in node["context"]:
            if ref["name"] == "expense-policy":
                ref["name"] = "travel-policy"
    revised_cases = tuple(
        case.model_copy(update={"expected": {"action": "approve", "reason": "eligible"}})
        if case.id == "over-limit"
        else case
        for case in cases
    )
    return Plan.model_validate(data), revised_cases


def benchmark_revalidation(
    revisions: tuple[Deployment, ...], config: Runtime, gates: Gates, repeats: int
) -> tuple[tuple[Report, ...], dict]:
    start = perf_counter()
    reports = tuple(
        validate(revision.baseline, revision.approved, revision.cases, config, gates, repeats)
        for revision in revisions
    )
    wall_ms = (perf_counter() - start) * 1000
    samples = [
        sample
        for report in reports
        for sample in (*report.baseline_samples, *report.candidate_samples)
    ]
    return reports, {
        "plans": [report.candidate.name for report in reports],
        "passed": all(report.passed for report in reports),
        "paired_cases": sum(len(report.candidate_samples) for report in reports),
        "agent_executions": len(samples),
        "input_tokens": sum(sample.input_tokens for sample in samples),
        "output_tokens": sum(sample.output_tokens for sample in samples),
        "estimated_cost_usd": sum(sample.cost_usd for sample in samples),
        "wall_ms": wall_ms,
        "results": [comparison(report) for report in reports],
    }


def run(repeats: int = 5, trace_output: Path | None = None) -> dict:
    contract = compile_task(Task.model_validate_json((FIXTURES / "task.json").read_text()))
    cases = TypeAdapter(tuple[Case, ...]).validate_json((FIXTURES / "cases.json").read_text())
    alternatives = TypeAdapter(tuple[ModelAlternative, ...]).validate_json(
        (FIXTURES / "alternatives.json").read_text()
    )
    config = runtime()
    export = capture(contract, cases, config)
    if trace_output is not None:
        trace_output.write_text(json.dumps(export, indent=2) + "\n", encoding="utf-8")
    plan, historical = inspect_history(export, contract)
    gates = Gates(max_mean_cost_ratio=1)
    candidates = optimize(plan, first_version=plan.version + 1, alternatives=alternatives)
    reports = [validate(plan, candidate, cases, config, gates, repeats) for candidate in candidates]
    best = select_best(reports)
    selected = next(candidate for candidate in candidates if candidate.ref == best.candidate)
    if not {"parallelize", "deduplicate", "reduce-context"} <= set(selected.changes) or not any(
        change.startswith("select-model:") for change in selected.changes
    ):
        raise RuntimeError("selected candidate should improve the execution graph and context")
    if all(report.passed for report in reports):
        raise RuntimeError("expected at least one quality regression to be rejected")

    with Registry() as store:
        store.put(plan, *candidates)
        for report in reports:
            store.record(report, approve=report.candidate == best.candidate)
        enforced = store.enforce(selected.ref, cases[0].inputs, config)
        if enforced.output != cases[0].expected:
            raise RuntimeError("enforcement returned the wrong decision")
        boundary = next(case for case in cases if case.id == "at-limit")
        before_change = store.enforce(selected.ref, boundary.inputs, config)
        try:
            ExecutionState(selected).start(selected.output)
        except ExecutionError as error:
            blocked_transition = str(error)
        else:
            raise RuntimeError("expected the guard to refuse an out-of-order transition")

        travel, travel_cases = travel_workflow(plan, cases)
        travel_candidate = next(
            candidate
            for candidate in optimize(travel, 2, alternatives=alternatives)
            if candidate.changes == selected.changes
        )
        store.put(travel, travel_candidate)
        travel_report = validate(travel, travel_candidate, travel_cases, config, gates, repeats)
        if store.record(travel_report, approve=True).status != "approved":
            raise RuntimeError("expected the independent travel plan to qualify")

        changed = replace(
            config,
            contexts={
                **config.contexts,
                "expense-policy": json.dumps({**POLICY, "maximum_usd": 350}),
            },
            versions={**config.versions, "context:expense-policy": "2026-02"},
        )
        jobs = store.invalidate(*detect_changes(config.versions, changed.versions))
        try:
            store.enforce(selected.ref, cases[0].inputs, changed)
        except PreflightError as error:
            blocked_invalidated = str(error)
        else:
            raise RuntimeError("expected enforcement to refuse an invalidated revision")

        new_cases = tuple(
            case.model_copy(update={"expected": {"action": "deny", "reason": "limit"}})
            if case.id == "at-limit"
            else case
            for case in cases
        )
        previous = (
            Deployment(plan, selected, new_cases),
            Deployment(travel, travel_candidate, travel_cases),
        )
        portfolio = tuple(deployment.approved.ref for deployment in previous)
        targets = store.revalidation_targets(portfolio)
        if targets != (selected.ref,):
            raise RuntimeError("expected only the expense deployment to require revalidation")

        revisions = tuple(
            Deployment(
                refresh(
                    deployment.baseline,
                    changed.versions,
                    store.next_version(deployment.baseline.name),
                ),
                refresh(
                    deployment.approved,
                    changed.versions,
                    store.next_version(deployment.approved.name) + 1,
                ),
                deployment.cases,
            )
            for deployment in previous
        )
        selected_revisions = tuple(
            new for old, new in zip(previous, revisions, strict=True) if old.approved.ref in targets
        )
        targeted, targeted_summary = benchmark_revalidation(
            selected_revisions, changed, gates, repeats
        )
        full, full_summary = benchmark_revalidation(revisions, changed, gates, repeats)
        full_by_ref = {report.candidate: report for report in full}
        if (
            not targeted_summary["passed"]
            or not full_summary["passed"]
            or any(
                [sample.quality for sample in report.candidate_samples]
                != [sample.quality for sample in full_by_ref[report.candidate].candidate_samples]
                for report in targeted
            )
        ):
            raise RuntimeError("targeted and full revalidation did not agree on the shared plan")
        upgraded = selected_revisions[0]
        store.put(upgraded.baseline, upgraded.approved)
        replacement = store.record(targeted[0], approve=True, revalidates=selected.ref)
        remaining = [job for job in store.pending_revalidation() if job.plan == selected.ref]
        if replacement.status != "approved" or remaining:
            raise RuntimeError("expected approval to resolve the deployment's revalidation job")
        after_change = store.enforce(upgraded.approved.ref, boundary.inputs, changed)
        if before_change.output == after_change.output:
            raise RuntimeError(
                "the policy change should alter the previously approved boundary decision"
            )

        # These exact combinations never appeared in the tuning or revalidation fixtures.
        holdouts = (
            Case(
                id="new-349",
                inputs={"person": "active", "amount": 349, "category": "equipment"},
                expected={"action": "approve", "reason": "eligible"},
            ),
            Case(
                id="new-351",
                inputs={"person": "active", "amount": 351, "category": "equipment"},
                expected={"action": "deny", "reason": "limit"},
            ),
        )
        holdout_results = []
        for holdout in holdouts:
            new = store.enforce(upgraded.approved.ref, holdout.inputs, changed)
            if new.output != holdout.expected:
                raise RuntimeError(f"requalified plan failed holdout {holdout.id}")
            holdout_results.append({"case": holdout.id, "output": new.output})
        return {
            "provider": "deterministic mock",
            "live_provider_results": None,
            "timing_basis": "Measured local wall time with simulated tool and model delays",
            "usage_basis": "Mock token units are UTF-8 bytes, with synthetic prices",
            "repeats": repeats,
            "historical_discovery": historical,
            "selection_order": [
                "lower estimated cost",
                "lower p95 latency",
                "fewer tokens",
                "plan reference",
            ],
            "approved_candidate": comparison(best),
            "approved_changes": selected.changes,
            "candidates": [
                {
                    "changes": candidate.changes,
                    "status": "approved"
                    if report == best
                    else ("eligible" if report.passed else "rejected"),
                    **comparison(report),
                }
                for candidate, report in zip(candidates, reports, strict=True)
            ],
            "enforced_result": enforced.model_dump(mode="json"),
            "blocked_transition": blocked_transition,
            "after_invalidation": blocked_invalidated,
            "revalidation_jobs": [
                job.model_dump(mode="json") for job in jobs if job.plan in portfolio
            ],
            "targeted_revalidation": targeted_summary,
            "full_revalidation": full_summary,
            "requalified_plan": upgraded.approved.ref.model_dump(),
            "replacement_status": replacement.status,
            "remaining_revalidation_jobs_for_deployment": len(remaining),
            "changed_decision": {
                "case": boundary.id,
                "before": before_change.output,
                "after": after_change.output,
            },
            "held_out_inputs": holdout_results,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--trace-output", type=Path)
    options = parser.parse_args()
    result = json.dumps(run(options.repeats, options.trace_output), indent=2)
    if options.output:
        options.output.write_text(result + "\n", encoding="utf-8")
    print(result)


if __name__ == "__main__":
    main()

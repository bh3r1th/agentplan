"""Regression tests for release trust boundaries and adoption paths."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event, Lock

import pytest
from conftest import FIXTURES

from agentplan_aepm import Change, PreflightError, Registry, discover, validate
from agentplan_aepm.ir import Plan
from examples.adoption.academy_demo import demonstrate as adopt_academy
from examples.quickstart import demonstrate as start_declarative


def test_independent_langgraph_agent_and_declarative_quickstarts(tmp_path):
    trace = tmp_path / "academy.json"
    external = adopt_academy(trace)
    assert external["historical_runs"] == 3
    assert len(json.loads(trace.read_text())["spans"]) == 12
    assert external["retrieval_calls_per_run"] == {"original": 2, "managed": 1}
    assert external["held_out_answer"] == "Pascal"
    assert set(external["changes"]) >= {
        "deduplicate",
        "reduce-context",
        "select-model:mock/compact",
    }
    assert (
        external["mean_mock_input_units"]["managed"] < external["mean_mock_input_units"]["original"]
    )
    fresh = start_declarative()
    assert fresh["operations"] == {"original": 4, "approved": 3}
    assert fresh["result"]["action"] == "approve"


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("duplicate-span", "repeats a span ID"),
        ("parent-dropped", "complete span IDs, parents and timestamps"),
        ("no-end", "complete span IDs, parents and timestamps"),
        ("duplicate-predecessor", "repeats a predecessor ID"),
        ("unsupported-extra", "unsupported or unbound operation"),
        ("unbound-extra", "unsupported or unbound operation"),
        ("conflicting-kind", "ambiguous trace operation"),
    ],
)
def test_damaged_trace_replay_fails_closed(plan, damage, reason):
    export = json.loads((FIXTURES / "trace.json").read_text())
    spans = export["resourceSpans"][0]["scopeSpans"][0]["spans"]
    if damage == "duplicate-span":
        spans.append(spans[0].copy())
    elif damage == "parent-dropped":
        spans[0]["parentSpanId"] = "ffffffffffffffff"
    elif damage == "no-end":
        spans[0].pop("endTimeUnixNano")
    elif damage == "duplicate-predecessor":
        parents = spans[-1]["attributes"][-1]["value"]["arrayValue"]["values"]
        parents.append(parents[0])
    elif damage in {"unsupported-extra", "unbound-extra"}:
        role = "EMBEDDING" if damage == "unsupported-extra" else "TOOL"
        spans.append(
            {
                **spans[0],
                "spanId": "eeeeeeeeeeeeeeee",
                "name": "extra",
                "attributes": [{"key": "openinference.span.kind", "value": {"stringValue": role}}],
            }
        )
    else:
        spans[0]["attributes"].append(
            {"key": "gen_ai.request.model", "value": {"stringValue": "mock"}}
        )
    with pytest.raises(ValueError, match=reason):
        discover(export, "broken", replay=plan)


def test_inspection_calls_out_missing_evidence(plan):
    export = json.loads((FIXTURES / "trace.json").read_text())
    span = export["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    span.pop("endTimeUnixNano")
    span["attributes"].pop()
    observed = discover(export, "partial")
    assert not observed.plan.executable
    assert any("Trace is incomplete" in warning for warning in observed.warnings)
    assert any("Chronological edges are illustrative" in warning for warning in observed.warnings)


def test_approved_context_bytes_and_artifact_are_checked(plan, cases, runtime_config):
    changed = replace(runtime_config, contexts={**runtime_config.contexts, "expense-policy": "{}"})
    with Registry() as registry:
        registry.put(plan)
        evidence = validate(plan, plan, cases[:1], runtime_config)
        assert evidence.context_digests["expense-policy"]
        registry.record(evidence, approve=True)
        with pytest.raises(PreflightError, match="context content differs from approval"):
            registry.enforce(plan.ref, cases[0].inputs, changed)
        assert (
            registry.enforce(plan.ref, cases[0].inputs, runtime_config).output == cases[0].expected
        )
        modified = plan.model_copy(update={"changes": ("tampered",)})
        registry.db.execute("UPDATE plans_v1 SET plan=?", [modified.model_dump_json()])
        with pytest.raises(ValueError, match="stored plan fingerprint mismatch"):
            registry.enforce(plan.ref, cases[0].inputs, runtime_config)


def test_legacy_context_evidence_is_readable_but_cannot_admit_context(plan, cases, runtime_config):
    with Registry() as registry:
        registry.put(plan)
        report = validate(plan, plan, cases[:1], runtime_config)
        registry.record(report, approve=True)
        legacy = report.model_dump(mode="json", exclude={"context_digests"})
        registry.db.execute("UPDATE plans_v1 SET report=?", [json.dumps(legacy)])
        assert registry.get(plan.ref).status == "approved"
        with pytest.raises(PreflightError, match="approval lacks context evidence"):
            registry.enforce(plan.ref, cases[0].inputs, runtime_config)


def test_fallback_must_have_valid_bound_context(plan, cases, runtime_config):
    data = plan.model_dump(mode="json")
    data["version"] = 2
    data["fallback"] = plan.ref.model_dump()
    data["dependencies"].append({"kind": "tool", "name": "primary-only", "version": "1"})
    primary = Plan.model_validate(data)
    versions = {**runtime_config.versions, "tool:primary-only": "1"}
    with Registry() as registry:
        registry.put(plan, primary)
        registry.record(validate(plan, plan, cases[:1], runtime_config), approve=True)
        registry.record(
            validate(plan, primary, cases[:1], replace(runtime_config, versions=versions)),
            approve=True,
        )
        assert registry.enforce(primary.ref, cases[0].inputs, runtime_config).plan == plan.ref
        stale = replace(
            runtime_config, contexts={**runtime_config.contexts, "expense-policy": "{}"}
        )
        with pytest.raises(PreflightError, match="context content differs from approval"):
            registry.enforce(primary.ref, cases[0].inputs, stale)


def test_invalidation_blocks_new_runs_while_an_admitted_run_finishes(plan, cases, runtime_config):
    started = Event()
    finish = Event()
    calls = []

    def paused(arguments, context):
        calls.append(1)
        started.set()
        assert finish.wait(timeout=8)
        return runtime_config.tools["employee"](arguments, context)

    contexts = dict(runtime_config.contexts)
    live = replace(
        runtime_config, tools={**runtime_config.tools, "employee": paused}, contexts=contexts
    )
    with Registry() as registry, ThreadPoolExecutor(max_workers=2) as pool:
        registry.put(plan)
        registry.record(validate(plan, plan, cases[:1], runtime_config), approve=True)
        active = pool.submit(registry.enforce, plan.ref, cases[0].inputs, live)
        try:
            assert started.wait(timeout=5)
            contexts["expense-policy"] = "{}"
            changed = pool.submit(
                registry.invalidate, Change(kind="context", name="expense-policy", version="next")
            )
            assert changed.result(timeout=5)[0].plan == plan.ref
            with pytest.raises(PreflightError, match="invalidated"):
                registry.enforce(plan.ref, cases[0].inputs, live)
            assert len(calls) == 1
        finally:
            finish.set()
        assert active.result(timeout=5).output == cases[0].expected


def test_concurrent_memoization_is_single_flight_and_run_local(plan, cases, runtime_config):
    from agentplan_aepm import execute_candidate

    data = plan.model_dump(mode="json")
    data["parallelism"] = 4
    for node in data["nodes"][:2]:
        node["cache"] = True
    cached = Plan.model_validate(data)
    calls = []
    lock = Lock()

    def employee(arguments, context):
        with lock:
            calls.append(arguments["person"])
        return runtime_config.tools["employee"](arguments, context)

    runtime = replace(runtime_config, tools={**runtime_config.tools, "employee": employee})
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda case: execute_candidate(cached, case.inputs, runtime), cases[:2])
        )
    assert [result.cache_hits for result in results] == [1, 1]
    assert calls == ["active", "active"]
    assert [result.output for result in results] == [case.expected for case in cases[:2]]

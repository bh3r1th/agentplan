import json

import pytest
from conftest import FIXTURES
from pydantic import ValidationError

from agentplan_aepm.discovery import discover
from agentplan_aepm.ir import Plan
from agentplan_aepm.optimize import ModelAlternative, optimize
from agentplan_aepm.runtime import execute_candidate


def test_plan_round_trip_preserves_identity(plan):
    assert Plan.model_validate_json(plan.model_dump_json()).fingerprint == plan.fingerprint
    assert plan.graph().has_edge("lookup", "decision")
    assert "tool:request" in {dep.key for dep in plan.dependencies}


@pytest.mark.parametrize(
    ("violation", "message"),
    [
        ("cycle", "acyclic"),
        ("unknown-node", "acyclic"),
        ("missing-data", "declared arguments"),
        ("unauthorized-tool", "not declared and permitted"),
        ("unsafe-cache", "cannot cache"),
        ("token-cap", "token limits"),
        ("missing-context", "missing dependency for context"),
    ],
)
def test_invalid_graphs_fail_at_compile_boundary(plan, violation, message):
    data = plan.model_dump(mode="json")
    if violation == "cycle":
        data["nodes"][0]["after"] = [{"node": "decision"}]
    elif violation == "unknown-node":
        data["nodes"][0]["after"] = [{"node": "not-present"}]
    elif violation == "missing-data":
        data["nodes"][0]["bindings"] = {}
    elif violation == "unauthorized-tool":
        data["limits"]["permitted_tools"] = []
    elif violation == "unsafe-cache":
        data["nodes"][2]["cache"] = True
    elif violation == "token-cap":
        data["limits"]["max_input_tokens_per_call"] = 64
    elif violation == "missing-context":
        data["dependencies"] = [dep for dep in data["dependencies"] if dep["kind"] != "context"]
    with pytest.raises(ValidationError, match=message):
        Plan.model_validate(data)


def test_parallelism_preserves_mandatory_edges_and_cap(plan, candidates):
    parallel = next(p for p in candidates if p.changes == ("parallelize",))
    assert parallel.limits == plan.limits
    assert parallel.parallelism == 4
    assert not parallel.graph().has_edge("lookup", "request")
    assert parallel.graph().has_edge("request", "decision")


def test_deduplication_rebinds_data_and_preserves_dependencies(plan, candidates):
    dedup = next(p for p in candidates if p.changes == ("deduplicate",))
    assert len(dedup.nodes) == len(plan.nodes) - 1
    assert dedup.nodes[-1].bindings["audit"].ref == "lookup"
    assert dedup.dependencies == plan.dependencies


def test_cache_reuses_calls_without_cross_run_state(plan, cases, runtime_config):
    cached = next(p for p in optimize(plan, 2) if p.changes == ("enable-cache",))
    one = execute_candidate(cached, cases[0].inputs, runtime_config)
    two = execute_candidate(cached, cases[1].inputs, runtime_config)
    assert one.cache_hits == two.cache_hits == 1
    assert one.output == cases[0].expected
    assert two.output == cases[1].expected


def test_model_selection_requires_existing_permission(plan):
    with pytest.raises(ValueError, match="must be permitted"):
        optimize(
            plan, 2, alternatives=(ModelAlternative(provider="mock", model="new", version="1"),)
        )


def test_otlp_trace_candidate_is_unresolved_and_replay_is_checked(plan):
    export = json.loads((FIXTURES / "trace.json").read_text())
    result = discover(export, "historical")
    assert not result.plan.executable and not result.plan.coverage_complete
    assert len(result.observations) == 4
    assert result.observations[0].elapsed_ms == 0.5
    assert discover(export, "historical", replay=plan).plan.fingerprint == plan.fingerprint
    first = export["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    first["attributes"][1]["value"]["stringValue"] = "other-tool"
    with pytest.raises(ValueError, match="do not match"):
        discover(export, "historical", replay=plan)


def test_openinference_trace_selection():
    export = [
        {
            "context": {"trace_id": name, "span_id": "1"},
            "attributes": {
                "openinference.span.kind": "LLM",
                "llm.model_name": "model",
                "llm.provider": "provider",
            },
        }
        for name in ("one", "two")
    ]
    with pytest.raises(ValueError, match="select exactly one trace"):
        discover(export, "historical")
    result = discover(export, "historical", trace_id="two")
    assert result.trace_id == "two"
    assert result.plan.nodes[0].inference.model_id == "provider/model"


@pytest.mark.parametrize(
    ("alteration", "message"),
    [
        ("missing-edges", "complete instrumented edges"),
        ("reversed-order", "preceded dependency completion"),
        ("incorrect-edges", "dependency edges do not match"),
        ("failed-span", "successful observed execution"),
    ],
)
def test_trace_replay_requires_successful_agreement_on_dispatch_edges(plan, alteration, message):
    export = json.loads((FIXTURES / "trace.json").read_text())
    span = export["resourceSpans"][0]["scopeSpans"][0]["spans"][-1]
    if alteration == "missing-edges":
        span["attributes"].pop()
    elif alteration == "reversed-order":
        span["startTimeUnixNano"] = "1"
    elif alteration == "incorrect-edges":
        span["attributes"][-1]["value"]["arrayValue"]["values"].pop()
    else:
        span["status"] = {"code": 2}
    with pytest.raises(ValueError, match=message):
        discover(export, "historical", replay=plan)


def test_optimizer_retains_hard_order_endpoints_even_when_calls_match(plan):
    data = plan.model_dump(mode="json")
    data["nodes"] = [data["nodes"][1], data["nodes"][0], *data["nodes"][2:]]
    data["nodes"][2]["after"][0]["relaxable"] = False
    baseline = Plan.model_validate(data)
    for candidate in optimize(baseline, 2):
        assert candidate.graph().has_edge("lookup", "request")

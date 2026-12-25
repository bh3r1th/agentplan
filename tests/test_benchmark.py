import json

from examples.benchmark import run


def test_trace_to_requalification_vertical_slice(tmp_path):
    trace = tmp_path / "history.json"
    evidence = run(repeats=1, trace_output=trace)
    assert evidence["provider"] == "deterministic mock"
    assert evidence["live_provider_results"] is None
    history = evidence["historical_discovery"]
    assert history["edge_source"] == "instrumented"
    assert history["traces"] == 6
    assert history["mean_duplicate_context_bytes"] > 0
    assert ["lookup", "decision"] in [list(edge) for edge in history["observed_edges"]]
    assert len(json.loads(trace.read_text())["spans"]) == 30
    winner = evidence["approved_candidate"]
    assert winner["passed"]
    assert winner["candidate_metrics"]["mean_quality"] == 1
    assert (
        winner["candidate_metrics"]["mean_input_tokens"]
        < winner["baseline_metrics"]["mean_input_tokens"]
    )
    assert any(row["status"] == "rejected" for row in evidence["candidates"])
    assert evidence["blocked_transition"] == "unauthorized dispatch transition for decision"
    assert "invalidated" in evidence["after_invalidation"]
    targeted = evidence["targeted_revalidation"]
    full = evidence["full_revalidation"]
    assert targeted["plans"] == ["expense"]
    assert full["plans"] == ["expense", "travel-expense"]
    assert targeted["passed"] and full["passed"]
    assert targeted["agent_executions"] < full["agent_executions"]
    assert targeted["input_tokens"] < full["input_tokens"]
    assert targeted["estimated_cost_usd"] < full["estimated_cost_usd"]
    assert evidence["replacement_status"] == "approved"
    assert evidence["remaining_revalidation_jobs_for_deployment"] == 0
    assert evidence["changed_decision"]["before"]["action"] == "approve"
    assert evidence["changed_decision"]["after"]["action"] == "deny"
    assert [holdout["output"]["action"] for holdout in evidence["held_out_inputs"]] == [
        "approve",
        "deny",
    ]

from dataclasses import replace

import pytest

from agentplan_aepm.ir import Plan
from agentplan_aepm.registry import Change, Registry, detect_changes
from agentplan_aepm.runtime import ExecutionError, PreflightError, execute_candidate
from agentplan_aepm.validation import Gates, validate


def test_quality_gates_even_when_shortcut_is_cheaper(plan, candidates, cases, runtime_config):
    cheap = next(p for p in candidates if p.changes == ("select-model:mock/shortcut",))
    report = validate(plan, cheap, cases, runtime_config, Gates(min_quality=0.8))
    assert not report.passed
    assert report.candidate_metrics.mean_quality > 0.8
    assert report.candidate_metrics.mean_cost_usd < report.baseline_metrics.mean_cost_usd
    assert any("missing-receipt" in violation for violation in report.violations)


def test_mandatory_constraints_are_checked_before_dispatch(plan, cases, runtime_config):
    data = plan.model_dump(mode="json")
    data["limits"]["max_context_bytes"] += 1
    report = validate(plan, Plan.model_validate(data), cases, runtime_config)
    assert not report.passed
    assert report.violations == ("mandatory limit expanded: max_context_bytes",)
    assert report.baseline_metrics is None and report.candidate_metrics is None


def test_budget_enforcement_and_stale_manifest(plan, cases, runtime_config):
    stale = replace(runtime_config, versions={})
    with pytest.raises(PreflightError, match="stale dependencies"):
        execute_candidate(plan, cases[0].inputs, stale)
    data = plan.model_dump(mode="json")
    data["limits"]["max_context_bytes"] = 1
    with pytest.raises(PreflightError, match="context byte limit"):
        execute_candidate(Plan.model_validate(data), cases[0].inputs, runtime_config)
    data = plan.model_dump(mode="json")
    data["nodes"][-1]["inference"]["max_input_tokens"] = 1
    with pytest.raises(ExecutionError) as error:
        execute_candidate(Plan.model_validate(data), cases[0].inputs, runtime_config)
    assert "input token limit" in str(error.value.__cause__)


def test_registry_persists_approval_and_blocks_revision_mutation(
    tmp_path, plan, cases, runtime_config
):
    path = tmp_path / "registry.duckdb"
    with Registry(path) as store:
        store.put(plan)
        with pytest.raises(PreflightError, match="candidate"):
            store.enforce(plan.ref, cases[0].inputs, runtime_config)
        evidence = validate(plan, plan, cases[:1], runtime_config)
        with pytest.raises(ValueError, match="does not match"):
            store.record(evidence.model_copy(update={"candidate_digest": "wrong"}), approve=True)
        assert store.record(evidence, approve=True).status == "approved"
        with pytest.raises(ValueError, match="immutable"):
            store.put(plan.model_copy(update={"changes": ("tampered",)}))
    with Registry(path) as store:
        assert store.enforce(plan.ref, cases[0].inputs, runtime_config).output == cases[0].expected


def test_invalidation_scopes_and_manifest_removals(plan):
    incomplete = plan.model_copy(update={"name": "incomplete", "coverage_complete": False})
    other = Plan.model_validate(
        {
            **plan.model_dump(),
            "name": "other",
            "dependencies": [
                *plan.dependencies,
                {"kind": "prompt", "name": "unrelated", "version": "1"},
            ],
        }
    )
    with Registry() as store:
        store.put(plan, incomplete, other)
        changes = detect_changes({"prompt:unrelated": "1"}, {})
        assert len(changes) == 1 and changes[0].version is None
        impacted = store.invalidate(*changes)
        assert {(job.plan.name, job.scope) for job in impacted} == {
            ("incomplete", "broad"),
            ("other", "targeted"),
        }
        assert store.invalidate(*changes) == ()
        assert len(store.pending_revalidation()) == 2
        assert store.get(plan.ref).status == "candidate"


def test_revalidation_uses_latest_dependency_change(plan, cases, runtime_config):
    with Registry() as store:
        store.put(plan)
        for version in ("2026-02", "2026-03"):
            store.invalidate(Change(kind="context", name="expense-policy", version=version))
        jobs = store.pending_revalidation()
        assert len(jobs) == 1 and jobs[0].change.version == "2026-03"
        deps = tuple(
            dep.model_copy(update={"version": "2026-03"})
            if dep.key == "context:expense-policy"
            else dep
            for dep in plan.dependencies
        )
        updated = plan.model_copy(update={"version": 2, "dependencies": deps})
        current = replace(
            runtime_config,
            versions={**runtime_config.versions, "context:expense-policy": "2026-03"},
        )
        store.put(updated)
        report = validate(updated, updated, cases[:1], current)
        assert store.record(report, approve=True, revalidates=plan.ref).status == "approved"
        assert store.pending_revalidation() == ()


def test_explicit_fallback_before_dispatch_only(plan, cases, runtime_config):
    primary = plan.model_copy(update={"version": 2, "fallback": plan.ref})
    with Registry() as store:
        store.put(plan, primary)
        store.record(validate(plan, plan, cases[:1], runtime_config), approve=True)
        store.record(validate(plan, primary, cases[:1], runtime_config), approve=True)
        assert store.enforce(primary.ref, cases[0].inputs, runtime_config).plan == primary.ref

        calls = []

        def fail(arguments, context):
            calls.append(arguments)
            raise ValueError("tool dispatch failed")

        failing = replace(runtime_config, tools={**runtime_config.tools, "employee": fail})
        with pytest.raises(ExecutionError, match="lookup"):
            store.enforce(primary.ref, cases[0].inputs, failing)
        assert len(calls) == 1

        key = "prompt:unused-experiment"
        data = primary.model_dump()
        data["version"] = 3
        data["dependencies"] += ({"kind": "prompt", "name": "unused-experiment", "version": "1"},)
        stale_primary = Plan.model_validate(data)
        with_dependency = replace(runtime_config, versions={**runtime_config.versions, key: "1"})
        store.put(stale_primary)
        store.record(validate(plan, stale_primary, cases[:1], with_dependency), approve=True)
        assert store.enforce(stale_primary.ref, cases[0].inputs, runtime_config).plan == plan.ref


def test_mandatory_context_cannot_be_replaced_by_optional_context(plan, cases, runtime_config):
    data = plan.model_dump(mode="json")
    data["nodes"][-1]["context"] = [{"name": "expense-policy", "optional": True}]
    report = validate(plan, Plan.model_validate(data), cases, runtime_config)
    assert "mandatory context removed" in report.violations
    assert not report.passed


def test_cost_gate_uses_reported_usage(plan, cases, runtime_config):
    report = validate(plan, plan, cases[:1], runtime_config, Gates(max_mean_cost_usd=0))
    assert report.candidate_metrics.mean_quality == 1
    assert report.candidate_metrics.mean_cost_usd > 0
    assert report.violations == ("mean cost above threshold",)
    assert not report.passed


def test_guard_blocks_undeclared_premature_duplicate_and_excess_dispatch(plan):
    from agentplan_aepm.runtime import ExecutionState

    state = ExecutionState(plan)
    for node in ("invented-tool", "decision", "request"):
        with pytest.raises(ExecutionError, match="unauthorized dispatch"):
            state.start(node)
    with pytest.raises(ExecutionError, match="unauthorized completion"):
        state.complete("lookup")
    state.start("lookup")
    for node in ("lookup", "audit"):
        with pytest.raises(ExecutionError, match="unauthorized dispatch"):
            state.start(node)
    state.complete("lookup")
    with pytest.raises(ExecutionError, match="unauthorized dispatch"):
        state.start("lookup")
    for node in ("audit", "request", "decision"):
        state.start(node)
        state.complete(node)


def test_replacement_cannot_bypass_requalification_or_weaken_evidence(
    tmp_path, plan, cases, runtime_config
):
    from agentplan_aepm.registry import refresh

    key = "context:expense-policy"
    path = tmp_path / "current.duckdb"
    gates = Gates(max_mean_cost_ratio=1)
    with Registry(path) as store:
        store.put(plan)
        store.record(validate(plan, plan, cases[:2], runtime_config, gates), approve=True)
        store.invalidate(Change(kind="context", name="expense-policy", version="next"))

    stale = plan.model_copy(update={"version": 2})
    old_report = validate(stale, stale, cases[:2], runtime_config, gates)
    current = replace(runtime_config, versions={**runtime_config.versions, key: "next"})
    updated = refresh(plan, current.versions, 3)
    with Registry(path) as store:
        store.put(stale, updated)
        with pytest.raises(PreflightError, match="registry dependency state"):
            store.record(old_report, approve=True)
        with pytest.raises(PreflightError, match="invalidated"):
            store.enforce(plan.ref, cases[0].inputs, runtime_config)
        replacement = validate(updated, updated, cases[:2], current, gates)
        with pytest.raises(ValueError, match="requires explicit requalification"):
            store.record(replacement, approve=True)
        convenience = validate(updated, updated, cases[:1], current, gates)
        with pytest.raises(ValueError, match="fixture inputs"):
            store.record(convenience, approve=True, revalidates=plan.ref)
        relaxed = validate(updated, updated, cases[:2], current)
        with pytest.raises(ValueError, match="relaxed the approved gate"):
            store.record(relaxed, approve=True, revalidates=plan.ref)
        assert store.get(updated.ref).status == "candidate"
        assert store.record(replacement, approve=True, revalidates=plan.ref).status == "approved"
        assert store.get(plan.ref).status == "invalidated"
        assert store.pending_revalidation() == ()
        assert store.enforce(updated.ref, cases[0].inputs, current).output == cases[0].expected


def test_revalidation_portfolio_runs_broad_when_coverage_is_uncertain(plan):
    uncertain = plan.model_copy(update={"name": "uncertain", "coverage_complete": False})
    unaffected = plan.model_copy(update={"name": "unaffected"})
    with Registry() as store:
        store.put(uncertain, unaffected)
        store.invalidate(Change(kind="tool", name="external-lookup", version="2"))
        assert store.get(unaffected.ref).status == "candidate"
        assert store.revalidation_targets((uncertain.ref, unaffected.ref)) == (
            uncertain.ref,
            unaffected.ref,
        )


def test_cannot_drop_mandatory_ordering(plan, cases, runtime_config):
    data = plan.model_dump()
    data["nodes"][2]["after"] = ({"node": "lookup", "relaxable": False},)
    baseline = Plan.model_validate(data)
    data["nodes"][2]["after"] = ()
    report = validate(baseline, Plan.model_validate(data), cases, runtime_config)
    assert "mandatory ordering removed: lookup -> request" in report.violations
    assert not report.passed and not report.candidate_samples


def test_selection_rejects_mismatched_suites_and_unpaired_evidence(plan, cases, runtime_config):
    from agentplan_aepm.validation import select_best

    report = validate(plan, plan, cases[:2], runtime_config)
    incomplete = report.model_copy(
        update={
            "candidate_samples": (report.candidate_samples[0], report.candidate_samples[0]),
        }
    )
    assert not incomplete.passed
    assert select_best([incomplete, report]) == report
    unlike = validate(plan, plan, cases[2:4], runtime_config)
    with pytest.raises(ValueError, match="share a baseline, fixture suite"):
        select_best([report, unlike])


def test_cannot_reclassify_effectful_tool_as_pure(plan, cases, runtime_config):
    data = plan.model_dump()
    data["tools"][1]["pure"] = False
    original = Plan.model_validate(data)
    report = validate(original, plan, cases, runtime_config)
    assert "tool safety contract relaxed: request" in report.violations
    assert "effectful operations changed" in report.violations
    assert not report.passed and not report.candidate_samples


def test_rejected_candidate_cannot_return_to_approval(plan, candidates, cases, runtime_config):
    candidate = next(p for p in candidates if p.changes == ("select-model:mock/shortcut",))
    report = validate(plan, candidate, cases, runtime_config)
    with Registry() as store:
        store.put(plan, candidate)
        assert store.record(report, approve=True).status == "rejected"
        with pytest.raises(PreflightError, match="rejected"):
            store.enforce(candidate.ref, cases[0].inputs, runtime_config)
        with pytest.raises(ValueError, match="cannot validate a rejected revision"):
            store.record(report, approve=True)


@pytest.mark.parametrize("amount", [-1, True, "300"])
def test_invalid_expense_inputs_fail_closed(plan, cases, runtime_config, amount):
    inputs = {**cases[0].inputs, "amount": amount}
    with pytest.raises(ExecutionError, match="operation request failed") as error:
        execute_candidate(plan, inputs, runtime_config)
    assert "expense amount" in str(error.value.__cause__)


def test_cannot_bypass_mandatory_ordering_by_renaming_an_endpoint(plan, cases, runtime_config):
    baseline_data = plan.model_dump()
    baseline_data["nodes"][2]["after"] = ({"node": "lookup", "relaxable": False},)
    baseline = Plan.model_validate(baseline_data)
    edited = baseline.model_dump()
    edited["version"] = 2
    edited["nodes"][2]["id"] = "renamed-request"
    edited["nodes"][2]["after"] = ()
    edited["nodes"][-1]["bindings"]["request"]["ref"] = "renamed-request"
    report = validate(baseline, Plan.model_validate(edited), cases[:1], runtime_config)
    assert not report.passed and not report.candidate_samples
    assert "mandatory ordering removed: lookup -> request" in report.violations

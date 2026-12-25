from dataclasses import replace

import pytest
from pydantic import ValidationError

from agentplan_aepm import Case, Plan, PreflightError, Registry, Workload, validate
from agentplan_aepm.ir import canonical
from agentplan_aepm.providers import MockProvider
from examples.policy_agent import decision
from experiments import gemini


def test_workload_routes_before_dispatch_and_requalifies(plan, cases, runtime_config):
    sample = cases[0]
    size = len(canonical(sample.inputs).encode())
    fallback = plan.model_copy(update={"workload": Workload(max_bytes=150)})
    primary = plan.model_copy(
        update={
            "version": 2,
            "fallback": fallback.ref,
            "workload": Workload(max_bytes=size, categories={"person": ("active",)}),
        }
    )
    shifted = Case(
        id="shift",
        inputs={**sample.inputs, "person": "contractor"},
        expected={"action": "deny", "reason": "ineligible"},
    )
    with Registry() as registry:
        registry.put(fallback, primary)
        for p in (fallback, primary):
            registry.record(validate(p, p, (sample,), runtime_config), approve=True)
        assert registry.enforce(primary.ref, sample.inputs, runtime_config).plan == primary.ref
        assert registry.observe_workload(primary.ref, sample.inputs) is None
        calls = []

        def employee(*args):
            calls.append(1)
            return runtime_config.tools["employee"](*args)

        config = replace(runtime_config, tools={**runtime_config.tools, "employee": employee})
        with pytest.raises(PreflightError, match="workload shift"):
            registry.enforce(primary.ref, {**sample.inputs, "category": "x" * 4200}, config)
        assert not calls
        result = registry.enforce(primary.ref, shifted.inputs, config)
        assert result.plan == fallback.ref and result.output == shifted.expected and len(calls) == 2
        job = registry.observe_workload(primary.ref, shifted.inputs)
        assert job and registry.observe_workload(primary.ref, shifted.inputs) is None
        assert registry.revalidation_targets((fallback.ref, primary.ref)) == (primary.ref,)
        assert registry.enforce(primary.ref, sample.inputs, config).plan == fallback.ref
        new = fallback.model_copy(update={"version": 3})
        registry.put(new)
        with pytest.raises(ValueError, match="shifted workload"):
            registry.record(
                validate(new, new, (sample,), config), approve=True, revalidates=primary.ref
            )
        registry.record(
            validate(new, new, (sample, shifted), config), approve=True, revalidates=primary.ref
        )
        assert registry.pending_revalidation() == ()


def test_invalid_workload(plan):
    with pytest.raises(ValidationError, match="workload categories"):
        Plan.model_validate(
            {**plan.model_dump(), "workload": {"max_bytes": 100, "categories": {"missing": ["x"]}}}
        )
    assert not Workload(max_bytes=200, categories={"person": ("active",)}).accepts(
        {"person": "other"}
    )


def test_gemini_budget_and_credentials(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(gemini, "GeminiProvider", lambda *a, **kw: pytest.fail("unexpected client"))
    assert gemini.benchmark("example", 1, 4, 1)["max_generations"] == 48
    for limit in ("0.3", "0.01", "NaN", "Infinity", "-1"):
        with pytest.raises(ValueError):
            gemini.benchmark("example", 1, 4, limit, live=True)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        gemini.benchmark("example", 1, 4, 1, live=True)


def test_gemini_three_arm_benchmark_offline(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    monkeypatch.setattr(
        gemini, "GeminiProvider", lambda prices, api_key: MockProvider(decision, prices)
    )
    enforced = []
    enforce = Registry.enforce

    def observe(self, ref, inputs, config):
        enforced.append(ref)
        return enforce(self, ref, inputs, config)

    monkeypatch.setattr(Registry, "enforce", observe)
    result = gemini.benchmark("example", 1, 4, 1, live=True)
    assert result["passed"]
    assert len(enforced) == 12
    assert result["qualification_calls"] == 12
    assert set(result["evidence"]) == {"original", "manual_static", "aepm"}
    for arm, rows in result["evidence"].items():
        assert len(rows) == 12
        assert all(row["tool_calls"] == (3 if arm == "original" else 2) for row in rows)
        assert all(row["llm_calls"] == row["count_calls"] == 1 for row in rows)
    assert "test-only" not in str(result)


def test_window_targets_unchanged_deployment(plan, cases, runtime_config):
    from experiments.workloads import heldout

    ordinary, shift = ([c.inputs for c in heldout()[key]] for key in ("ordinary", "shift"))
    with Registry() as registry:
        registry.put(plan)
        registry.record(validate(plan, plan, cases[:1], runtime_config), approve=True)
        assert (
            registry.observe_window(plan.ref, "person", ordinary, ordinary, threshold=0.5) is None
        )
        with pytest.raises(ValueError):
            registry.observe_window(plan.ref, "person", ordinary, shift, threshold=0)
        job = registry.observe_window(plan.ref, "person", ordinary, shift, threshold=0.5)
        assert job and job.scope == "targeted" and job.change.kind == "workload"
        assert registry.get(plan.ref).status == "invalidated"
        assert registry.observe_window(plan.ref, "person", ordinary, shift, threshold=0.5) is None


def test_unprofiled_fallback_cannot_bypass_eligibility(plan, cases, runtime_config):
    primary = plan.model_copy(
        update={"version": 2, "fallback": plan.ref, "workload": Workload(max_bytes=150)}
    )
    with Registry() as registry:
        registry.put(plan, primary)
        for p in (plan, primary):
            registry.record(validate(p, p, cases[:1], runtime_config), approve=True)
        with pytest.raises(PreflightError, match="requires workload eligibility"):
            registry.enforce(
                primary.ref, {**cases[0].inputs, "category": "x" * 300}, runtime_config
            )


def test_failed_gemini_qualification_skips_comparison(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    calls = []

    def wrong(config, payload):
        calls.append(1)
        return {}

    monkeypatch.setattr(
        gemini, "GeminiProvider", lambda prices, api_key: MockProvider(wrong, prices)
    )
    result = gemini.benchmark("example", 1, 4, 1, live=True)
    assert not result["qualified"] and not result["passed"]
    assert "evidence" not in result and len(calls) == 12

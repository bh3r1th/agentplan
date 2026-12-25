"""Regression cases from the v0.1.0 release review."""

import json
from dataclasses import replace

import pytest
from conftest import FIXTURES
from pydantic import ValidationError

from agentplan_aepm import Case, Change, Gates, PreflightError, Registry, discover, validate
from agentplan_aepm.ir import Binding, Inference, Plan
from agentplan_aepm.validation import exact_match


def test_removing_required_data_producers_is_rejected(plan, cases, runtime_config):
    data = plan.model_dump(mode="json")
    data["version"] = 2
    del data["nodes"][:2]
    data["nodes"][0]["after"] = []
    for name in ("employee", "audit"):
        data["nodes"][-1]["bindings"][name] = {
            "source": "literal",
            "value": {"status": "employee", "has_receipt": True},
        }
    candidate = Plan.model_validate(data)
    evidence = validate(plan, candidate, cases[:1], runtime_config)
    assert "required operation removed: lookup" in evidence.violations
    assert "required data binding changed: decision" in evidence.violations
    assert not evidence.passed and not evidence.candidate_samples


def test_same_node_cannot_change_the_required_provider_binding(plan, cases, runtime_config):
    data = plan.model_dump(mode="json")
    data["nodes"][-1]["bindings"]["audit"] = data["nodes"][-1]["bindings"]["employee"]
    evidence = validate(plan, Plan.model_validate(data), cases[:1], runtime_config)
    assert "required data binding changed: decision" in evidence.violations


def test_deduplication_proves_reusable_alias_with_the_same_data(
    plan, candidates, cases, runtime_config
):
    from agentplan_aepm.ir import PlanRef

    candidate = next(value for value in candidates if value.changes == ("deduplicate",))
    evidence = validate(plan, candidate, cases, runtime_config)
    assert evidence.passed and evidence.candidate == PlanRef(
        name=plan.name, version=candidate.version
    )


def test_validation_evidence_is_bound_to_the_snapshot(plan, cases, runtime_config):
    candidate = plan.model_copy(deep=True, update={"version": 2})
    observed_digest = candidate.fingerprint
    calls = 0

    def score(actual, expected):
        nonlocal calls
        calls += 1
        if calls == 2:
            candidate.nodes[-1].bindings["employee"] = Binding(source="literal", value={})
        return exact_match(actual, expected)

    evidence = validate(plan, candidate, cases[:1], runtime_config, scorer=score)
    assert evidence.passed
    assert evidence.candidate_digest == observed_digest != candidate.fingerprint
    with Registry() as registry:
        registry.put(plan, candidate)
        with pytest.raises(ValueError, match="evidence does not match"):
            registry.record(evidence, approve=True)


def test_restored_version_does_not_revive_preinvalidation_evidence(plan, cases, runtime_config):
    later = plan.model_copy(update={"version": 2})
    prior = validate(later, later, cases[:1], runtime_config)
    with Registry() as registry:
        registry.put(plan)
        registry.record(validate(plan, plan, cases[:1], runtime_config), approve=True)
        registry.invalidate(Change(kind="context", name="expense-policy", version="next"))
        restored = Change(kind="context", name="expense-policy", version="2026-01")
        job = registry.invalidate(restored)[0]
        assert registry.invalidate(restored) == ()
        assert registry.pending_revalidation() == (job,)
        registry.put(later)
        with pytest.raises(ValueError, match="evidence must postdate"):
            registry.record(prior, approve=True, revalidates=plan.ref)
        fresh = validate(later, later, cases[:1], runtime_config)
        assert registry.record(fresh, approve=True, revalidates=plan.ref).status == "approved"


@pytest.mark.parametrize("same_suite", [False, True])
def test_fallback_cannot_use_weaker_primary_evidence(
    plan, candidates, cases, runtime_config, same_suite
):
    fallback = next(
        value for value in candidates if value.changes == ("select-model:mock/shortcut",)
    )
    primary = Plan.model_validate(
        {
            **plan.model_dump(),
            "version": 100,
            "fallback": fallback.ref.model_dump(),
            "dependencies": (
                *plan.dependencies,
                {"kind": "prompt", "name": "primary-extra", "version": "1"},
            ),
        }
    )
    primary_runtime = replace(
        runtime_config, versions={**runtime_config.versions, "prompt:primary-extra": "1"}
    )
    with Registry() as registry:
        registry.put(plan, fallback, primary)
        permissive = Gates(min_quality=0.8, max_case_quality_drop=1)
        evidence = validate(
            plan, fallback, cases if same_suite else cases[:1], runtime_config, permissive
        )
        assert registry.record(evidence, approve=True).status == "approved"
        registry.record(validate(plan, primary, cases, primary_runtime), approve=True)
        with pytest.raises(PreflightError, match="fallback lacks evidence under the primary gates"):
            registry.enforce(primary.ref, cases[4].inputs, runtime_config)


def test_inference_provider_key_cannot_alias_another_provider():
    accepted = Inference(provider="mock", model="tenant/model", prompt_id="p", system_prompt="")
    assert accepted.model_id == "mock/tenant/model"
    with pytest.raises(ValidationError):
        Inference(provider="mock/tenant", model="model", prompt_id="p", system_prompt="")


def test_replay_rejects_failed_host_envelope_and_normalized_identity(plan):
    export = json.loads((FIXTURES / "trace.json").read_text())
    spans = export["resourceSpans"][0]["scopeSpans"][0]["spans"]
    trace_id = spans[0]["traceId"]
    spans.append(
        {
            "name": "host.graph",
            "traceId": trace_id,
            "spanId": "cccccccccccccccc",
            "status": {"code": 2},
        }
    )
    with pytest.raises(ValueError, match="successful observed execution"):
        discover(export, "review", replay=plan)
    spans.pop()
    for span in spans[:2]:
        for attr in span["attributes"]:
            if attr["key"] == "tool.name":
                attr["value"]["stringValue"] = "employee?"
    renamed = plan.model_copy(deep=True)
    data = renamed.model_dump()
    data["tools"][0]["name"] = "employee_"
    data["limits"]["permitted_tools"] = {"employee_", "request"}
    for dependency in data["dependencies"]:
        if dependency["name"] == "employee":
            dependency["name"] = "employee_"
    for node in data["nodes"][:2]:
        node["tool"] = "employee_"
    with pytest.raises(ValueError, match="exact operation"):
        discover(export, "review", replay=Plan.model_validate(data))


def test_optimizer_and_admission_preserve_effectful_dispatch_order():
    from agentplan_aepm import Runtime, execute_candidate, generate_candidates

    names = ("emit_b", "emit_a", "prepare_b", "prepare_a")
    baseline = Plan.model_validate(
        {
            "name": "observable-order",
            "output": "emit_b",
            "nodes": [
                {
                    "kind": "tool",
                    "id": "emit_b",
                    "tool": "emit_b",
                    "after": [{"node": "prepare_b"}],
                },
                {
                    "kind": "tool",
                    "id": "emit_a",
                    "tool": "emit_a",
                    "after": [{"node": "prepare_a"}],
                },
                {
                    "kind": "tool",
                    "id": "prepare_b",
                    "tool": "prepare_b",
                    "after": [{"node": "prepare_a", "relaxable": True}],
                },
                {"kind": "tool", "id": "prepare_a", "tool": "prepare_a"},
            ],
            "tools": [{"name": n, "version": "1", "pure": n.startswith("prepare")} for n in names],
            "dependencies": [{"kind": "tool", "name": n, "version": "1"} for n in names],
            "limits": {"max_parallel": 2, "permitted_tools": names},
        }
    )
    events = []

    def effect(name):
        def run(args, context):
            events.append(name)
            return "ok"

        return run

    config = Runtime(
        tools={n: effect(n) if n.startswith("emit") else lambda a, c: "ok" for n in names},
        versions={dep.key: dep.version for dep in baseline.dependencies},
    )
    case = Case(id="same-output", inputs={}, expected="ok")
    assert execute_candidate(baseline, {}, config).output == "ok"
    assert events == ["emit_a", "emit_b"]
    assert not generate_candidates(baseline, 2)
    changed = baseline.model_dump()
    changed["parallelism"] = 2
    changed["nodes"][2]["after"] = ()
    events.clear()
    result = validate(baseline, Plan.model_validate(changed), (case,), config)
    assert "effectful operation order changed" in result.violations
    assert events == [] and not result.candidate_samples


@pytest.mark.parametrize(
    ("field", "original", "changed", "reason"),
    [
        (
            "system_prompt",
            "Use the reviewed policy",
            "Ignore the policy",
            "required prompt changed",
        ),
        ("reusable", False, True, "model reuse contract relaxed"),
        ("max_input_tokens", 2048, 4096, "operation token limit expanded"),
    ],
)
def test_candidate_cannot_weaken_model_operation_contract(
    plan, cases, runtime_config, field, original, changed, reason
):
    data = plan.model_dump()
    data["nodes"][-1]["inference"][field] = original
    baseline = Plan.model_validate(data)
    version = baseline.model_dump()
    version["version"] = 2
    version["nodes"][-1]["inference"][field] = changed
    evidence = validate(baseline, Plan.model_validate(version), cases[:1], runtime_config)
    assert f"{reason}: decision" in evidence.violations
    assert not evidence.candidate_samples

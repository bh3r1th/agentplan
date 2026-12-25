"""Replay frozen held-out cases with explicit preflight eligibility and monitoring."""

import json
from collections import Counter

from agentplan_aepm import PreflightError, Registry, Workload, validate
from examples.policy_agent import runtime
from experiments.measure import Meter
from experiments.workloads import heldout, inputs


def run():
    plan, tuning, _ = inputs()
    fallback = plan.model_copy(update={"workload": Workload(max_bytes=512)})
    primary = plan.model_copy(
        update={
            "version": 2,
            "fallback": fallback.ref,
            "workload": Workload(
                max_bytes=512, categories={"category": ("equipment", "travel", "entertainment")}
            ),
        }
    )
    config = runtime()
    groups = heldout()
    result = {}
    with Registry() as registry:
        registry.put(primary, fallback)
        for revision in (primary, fallback):
            report = validate(revision, revision, tuning, config)
            if not report.passed:
                raise ValueError(report.violations)
            registry.record(report, approve=True)
        for name, cases in groups.items():
            totals = Counter()
            for case in cases:
                meter = Meter()
                try:
                    response = registry.enforce(primary.ref, case.inputs, meter.attach(config))
                except PreflightError:
                    totals["refused"] += 1
                    totals["tools_on_refusal"] += meter.tool_calls
                    totals["generations_on_refusal"] += meter.llm_calls
                else:
                    totals["correct"] += int(response.output == case.expected)
                    totals["fallback"] += int(response.plan == fallback.ref)
            result[name] = dict(totals, attempts=len(cases))
        job = registry.observe_window(
            primary.ref,
            "person",
            [c.inputs for c in groups["ordinary"]],
            [c.inputs for c in groups["shift"]],
            threshold=0.5,
        )
        if not job:
            raise RuntimeError("missed distribution shift")
        result["targets"] = [
            p.version for p in registry.revalidation_targets((primary.ref, fallback.ref))
        ]
        result["fallback_after_invalidation"] = registry.enforce(
            primary.ref, groups["shift"][0].inputs, config
        ).plan.version
    return result


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))

"""Run the preregistered offline comparison and deployment experiments."""

import argparse
import json
import platform
from collections import Counter
from math import ceil
from pathlib import Path
from random import Random
from statistics import mean, median

from agentplan_aepm.ir import canonical
from agentplan_aepm.registry import Registry
from examples.policy_agent import runtime
from experiments.compare import CONTROLS, MAIN, evaluate, freeze, model_config
from experiments.resilience import SCENARIOS, deployment_portfolio, guard_probes, scenario_run
from experiments.workloads import heldout, inputs

COUNTS = (
    "tool_calls",
    "llm_calls",
    "count_calls",
    "input_tokens",
    "output_tokens",
    "provider_cached_tokens",
    "operation_cache_hits",
    "estimated_cost_usd",
)


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[max(0, ceil(fraction * len(ordered)) - 1)] if ordered else None


def summarize(rows):
    result = {}
    for split in ("ordinary", "shift", "all"):
        block = rows if split == "all" else [row for row in rows if row["split"] == split]
        result[split] = {}
        for arm in MAIN + CONTROLS:
            samples = [row for row in block if row["arm"] == arm]
            n = len(samples)
            completed = [row for row in samples if row["complete"]]
            result[split][arm] = {
                "attempts": n,
                "completions": len(completed),
                "correct": sum(r["correct"] for r in samples),
                "completion_rate": len(completed) / n,
                "correctness": sum(r["correct"] for r in samples) / n,
                "correctness_given_completion": (
                    sum(r["correct"] for r in completed) / len(completed) if completed else None
                ),
                "attempt_p50_ms": percentile([r["latency_ms"] for r in samples], 0.50),
                "attempt_p95_ms": percentile([r["latency_ms"] for r in samples], 0.95),
                "completed_p50_ms": percentile([r["latency_ms"] for r in completed], 0.50),
                "completed_p95_ms": percentile([r["latency_ms"] for r in completed], 0.95),
                "violations": dict(Counter(reason for r in samples for reason in r["violations"])),
                **{f"total_{key}": sum(r[key] for r in samples) for key in COUNTS},
            }
    return result


def paired_latency(rows, seed):
    by_case = {}
    for row in rows:
        if row["split"] == "ordinary" and row["complete"]:
            by_case.setdefault(row["case"], {}).setdefault(row["repeat"], {})[row["arm"]] = row[
                "latency_ms"
            ]
    comparisons = {}
    for lhs, rhs in (
        ("joint", "manual_static"),
        ("full_agentplan", "manual_static"),
        ("full_agentplan", "joint"),
        ("harness", "executor_baseline"),
        ("context", "executor_baseline"),
        ("inference", "executor_baseline"),
    ):
        by_block = [
            [
                measurements[lhs] - measurements[rhs]
                for measurements in repeats.values()
                if lhs in measurements and rhs in measurements
            ]
            for repeats in by_case.values()
        ]
        by_block = [block for block in by_block if block]
        if not by_block:
            continue
        rng = Random(seed)
        interval = []
        for _ in range(2000):
            draw = rng.choices(by_block, k=len(by_block))
            interval.append(median(value for block in draw for value in block))
        comparisons[f"{lhs}_minus_{rhs}"] = {
            "complete_pairs": sum(len(block) for block in by_block),
            "case_blocks": len(by_block),
            "median_ms": median(value for block in by_block for value in block),
            "bootstrap_case_interval_ms": [
                percentile(interval, 0.025),
                percentile(interval, 0.975),
            ],
        }
    return comparisons


def revalidation_summary(trials):
    results = {}
    for scenario in SCENARIOS:
        output = results[scenario] = {}
        for arm in ("targeted", "full"):
            rows = [row for row in trials if row["scenario"] == scenario and row["arm"] == arm]
            output[arm] = {
                "deployments": rows[0]["planned"],
                "qualified_per_repeat": [r["qualified"] for r in rows],
                "repeats": len(rows),
                "p50_wall_ms": percentile([row["wall_ms"] for row in rows], 0.5),
                "mean_fixture_pairs": mean(row["expected_pairs"] for row in rows),
                "mean_completed_runs": mean(row["completed_runs"] for row in rows),
                "mean_tool_calls": mean(row["tool_calls"] for row in rows),
                "mean_llm_calls": mean(row["llm_calls"] for row in rows),
                "mean_input_tokens": mean(row["input_tokens"] for row in rows),
                "mean_output_tokens": mean(row["output_tokens"] for row in rows),
                "mean_estimated_cost_usd": mean(row["estimated_cost_usd"] for row in rows),
            }
    return results


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_rows(path, rows):
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, sort_keys=True) + "\n")


def run(out: Path, repeats: int, tuning_repeats: int, resilience_repeats: int, seed: int):
    out.mkdir(parents=True, exist_ok=True)
    baseline, tuning, choices = inputs()
    fixtures = heldout()
    train = {canonical(case.inputs) for case in tuning}
    final = [canonical(case.inputs) for cases in fixtures.values() for case in cases]
    if train.intersection(final) or len(set(final)) != len(final):
        raise ValueError(
            "optimization and held-out cases must be disjoint and held-out inputs unique"
        )
    write_json(
        out / "workload.json",
        {
            "optimization": [case.model_dump() for case in tuning],
            "heldout": {
                split: [case.model_dump() for case in cases] for split, cases in fixtures.items()
            },
        },
    )
    config = runtime()
    with Registry() as store:
        joint, candidates, reports, overhead = freeze(
            baseline, tuning, choices, config, store, tuning_repeats
        )
        write_json(
            out / "optimization.json",
            {
                "overhead": overhead,
                "reports": [
                    {
                        "plan": candidate.model_dump(mode="json"),
                        "passed": report.passed,
                        "report": report.model_dump(mode="json"),
                    }
                    for candidate, report in zip(candidates, reports, strict=True)
                ],
            },
        )
        model = model_config(joint)
        choice = next(choice for choice in choices if choice.model_id == model.model_id)
        rows, ablation_ms = evaluate(
            baseline, joint, choice, fixtures, config, store, repeats, seed
        )
    write_rows(out / "comparative.jsonl", rows)
    probes = guard_probes(joint, tuning[0], config)
    config, portfolio = deployment_portfolio(baseline, joint, tuning, config)
    trials, revalidation, transitions = [], [], []
    for scenario in SCENARIOS:
        work, records, tested, transition = scenario_run(
            scenario, config, portfolio, fixtures["shift"], fixtures["ordinary"], resilience_repeats
        )
        trials.extend(work)
        revalidation.extend(records)
        probes.extend(tested)
        transitions.append(transition)
    write_rows(out / "revalidation.jsonl", revalidation)
    write_rows(out / "revalidation-trials.jsonl", trials)
    write_rows(out / "probes.jsonl", probes)
    result = {
        "parameters": {
            "repeats": repeats,
            "tuning_repeats": tuning_repeats,
            "resilience_repeats": resilience_repeats,
            "seed": seed,
        },
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "registry": "DuckDB in-memory",
            "provider": "deterministic mock",
            "live_provider_results": None,
        },
        "comparative": summarize(rows),
        "paired_latency": paired_latency(rows, seed),
        "optimization": overhead,
        "ablation_generation_ms": ablation_ms,
        "revalidation": revalidation_summary(trials),
        "transitions": transitions,
    }
    write_json(out / "summary.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("experiments/results"))
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--tuning-repeats", type=int, default=2)
    parser.add_argument("--resilience-repeats", type=int, default=3)
    parser.add_argument("--seed", type=int, default=20260317)
    args = parser.parse_args()
    if min(args.repeats, args.tuning_repeats, args.resilience_repeats) < 1:
        parser.error("repeat counts must be positive")
    run(args.out, args.repeats, args.tuning_repeats, args.resilience_repeats, args.seed)


if __name__ == "__main__":
    main()

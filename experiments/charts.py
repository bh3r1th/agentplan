"""Render comparison charts from an existing result bundle."""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter

ARMS = {
    "original": "Original",
    "manual_static": "Manual static",
    "harness": "Harness only",
    "context": "Context only",
    "inference": "Inference only",
    "joint": "Joint",
    "full_agentplan": "Full AgentPlan",
}
CHANGES = {
    "model": "Model behavior",
    "tool_schema": "Tool schema",
    "context_source": "Context source",
    "requirements": "Execution requirements",
    "workload_shift": "Workload shift",
}
BLUE = "#18547A"
PALE = "#85BDCD"
GREEN = "#327E64"
ORANGE = "#9C5125"
GRAY = "#617582"


def style(axis):
    axis.spines[["top", "right", "left"]].set_visible(False)
    axis.grid(axis="x", alpha=0.18)
    axis.set_axisbelow(True)
    axis.tick_params(axis="y", length=0)


def comparison(summary, path):
    ordinary = summary["comparative"]["ordinary"]
    shifted = summary["comparative"]["shift"]
    positions = list(range(len(ARMS)))
    rows = [ordinary[arm] for arm in ARMS]
    n = rows[0]["attempts"]
    fig, axes = plt.subplots(2, 2, figsize=(13.5, 8.4), layout="constrained")
    fig.suptitle("AgentPlan compared on held-out expense workloads", fontsize=19, weight="bold")
    ax = axes[0, 0]
    ax.set_title("Ordinary end-to-end latency", loc="left")
    ax.barh(
        [p - 0.16 for p in positions],
        [r["attempt_p50_ms"] for r in rows],
        height=0.28,
        color=PALE,
        label="P50",
    )
    ax.barh(
        [p + 0.16 for p in positions],
        [r["attempt_p95_ms"] for r in rows],
        height=0.28,
        color=BLUE,
        label="P95",
    )
    ax.set_xlabel("Measured wall time (ms)")
    ax.legend(frameon=False)
    ax = axes[0, 1]
    ax.set_title("Ordinary mock input usage", loc="left")
    ax.barh(positions, [r["total_input_tokens"] / n for r in rows], color=GREEN)
    ax.set_xlabel("Mean UTF-8 byte units per attempt")
    ax = axes[1, 0]
    ax.set_title("Ordinary estimated execution cost", loc="left")
    ax.barh(positions, [r["total_estimated_cost_usd"] for r in rows], color=ORANGE)
    ax.set_xlabel(f"Synthetic USD across {n} attempts per configuration")
    ax = axes[1, 1]
    ax.set_title("Correct decisions per attempt", loc="left")
    ax.barh(
        [p - 0.16 for p in positions],
        [r["correctness"] for r in rows],
        height=0.28,
        color=BLUE,
        label="Ordinary",
    )
    ax.barh(
        [p + 0.16 for p in positions],
        [shifted[arm]["correctness"] for arm in ARMS],
        height=0.28,
        color=ORANGE,
        label="Shifted",
    )
    ax.set_xlim(0, 1.04)
    ax.xaxis.set_major_formatter(PercentFormatter(1))
    ax.legend(frameon=False, loc="upper right", bbox_to_anchor=(1, 1.108), ncol=2)
    for ax in axes.flat:
        ax.set_yticks(positions, ARMS.values())
        ax.invert_yaxis()
        style(ax)
    fig.savefig(path, dpi=180, facecolor="white")
    plt.close(fig)


def resilience(summary, path):
    results = summary["revalidation"]
    positions = list(range(len(CHANGES)))
    fig, axes = plt.subplots(1, 2, figsize=(12.8, 4.9), layout="constrained")
    fig.suptitle("Revalidation work across controlled changes", fontsize=18, weight="bold")
    panels = (
        ("mean_llm_calls", "Model invocations", "Mean generation calls per trial"),
        ("p50_wall_ms", "Revalidation latency", "Median measured wall time (s)"),
    )
    for ax, (metric, title, xlabel) in zip(axes, panels, strict=True):
        ax.set_title(title, loc="left")
        divisor = 1000 if metric == "p50_wall_ms" else 1
        for offset, arm, color in ((-0.16, "targeted", GREEN), (0.16, "full", GRAY)):
            values = [results[change][arm][metric] / divisor for change in CHANGES]
            ax.barh(
                [p + offset for p in positions],
                values,
                height=0.28,
                color=color,
                label=arm.capitalize(),
            )
        ax.set_yticks(positions, CHANGES.values())
        ax.invert_yaxis()
        ax.set_xlabel(xlabel)
        ax.annotate(
            "No version event",
            xy=(0, 4 - 0.16),
            xytext=(4, 0),
            textcoords="offset points",
            va="center",
            fontsize=9,
            color=ORANGE,
        )
        ax.legend(frameon=False, loc="upper right")
        style(ax)
    fig.savefig(path, dpi=180, facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=Path("experiments/results"))
    args = parser.parse_args()
    summary = json.loads((args.results / "summary.json").read_text(encoding="utf-8"))
    comparison(summary, args.results / "comparison.png")
    resilience(summary, args.results / "revalidation.png")


if __name__ == "__main__":
    main()

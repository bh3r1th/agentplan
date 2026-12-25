"""Command-line workflows for discovery, approval, enforcement and evolution."""

import json
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, TypeVar

import duckdb
import networkx as nx
import typer
from pydantic import BaseModel, JsonValue, TypeAdapter

from agentplan_aepm.compiler import Task, compile_task
from agentplan_aepm.discovery import discover as discover_trace
from agentplan_aepm.ir import Plan, PlanRef
from agentplan_aepm.optimize import ModelAlternative
from agentplan_aepm.optimize import optimize as generate_candidates
from agentplan_aepm.registry import Change, Registry, detect_changes
from agentplan_aepm.runtime import Runtime
from agentplan_aepm.validation import Case, Gates, Report
from agentplan_aepm.validation import validate as benchmark

app = typer.Typer(no_args_is_help=True, help=__doc__, pretty_exceptions_show_locals=False)
ArtifactType = TypeVar("ArtifactType", bound=BaseModel)
RegistryPath = typer.Option(Path("agentplan.duckdb"), "--registry", help="DuckDB registry path.")


def _emit(value: BaseModel | dict | list) -> None:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    typer.echo(json.dumps(value, indent=2, sort_keys=True))


def _ref(text: str) -> PlanRef:
    name, sep, version = text.rpartition(":")
    if not sep:
        raise ValueError("plan references use NAME:VERSION")
    return PlanRef(name=name, version=int(version))


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _artifact(model: type[ArtifactType], path: Path) -> ArtifactType:
    return model.model_validate_json(path.read_text(encoding="utf-8"))


def _runtime(target: str) -> Runtime:
    module, sep, factory = target.partition(":")
    if not sep:
        raise ValueError("runtime factories use MODULE:FUNCTION")
    result = getattr(import_module(module), factory)()
    if not isinstance(result, Runtime):
        raise ValueError("runtime factory must return an agentplan.runtime.Runtime")
    return result


def _command(action: Callable[[], None]) -> None:
    try:
        action()
    except typer.Exit:
        raise
    except (
        duckdb.Error,
        ValueError,
        RuntimeError,
        KeyError,
        OSError,
        ImportError,
        AttributeError,
    ) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error


@app.command()
def discover(
    trace: Path,
    name: str = "discovered",
    trace_id: str | None = None,
    replay: Path | None = None,
) -> None:
    """Derive a reviewable topology from OTLP or OpenInference JSON."""
    _command(
        lambda: _emit(
            discover_trace(
                _read(trace), name, trace_id, _artifact(Plan, replay) if replay else None
            )
        )
    )


@app.command()
def compile(task: Path, registry: Path = RegistryPath) -> None:
    """Compile a declarative task and register the resulting candidate."""

    def action() -> None:
        plan = compile_task(_artifact(Task, task))
        with Registry(registry) as store:
            store.put(plan)
        _emit(plan)

    _command(action)


@app.command()
def explain(ref: str, registry: Path = RegistryPath) -> None:
    """Show lifecycle status, dependencies and execution topology."""

    def action() -> None:
        with Registry(registry) as store:
            entry = store.get(_ref(ref))
        graph = entry.plan.graph()
        _emit(
            {
                "status": entry.status,
                "plan": entry.plan.model_dump(mode="json"),
                "fingerprint": entry.plan.fingerprint,
                "edges": list(graph.edges),
                "topological_generations": [
                    sorted(level) for level in nx.topological_generations(graph)
                ],
                "validation_passed": entry.report.passed if entry.report else None,
            }
        )

    _command(action)


@app.command()
def optimize(
    ref: str,
    alternatives: Path | None = None,
    parallelism: int = 4,
    registry: Path = RegistryPath,
) -> None:
    """Register dependency-aware alternatives for benchmarking."""

    def action() -> None:
        choices = (
            TypeAdapter(tuple[ModelAlternative, ...]).validate_python(_read(alternatives))
            if alternatives
            else ()
        )
        with Registry(registry) as store:
            plan = store.get(_ref(ref)).plan
            candidates = generate_candidates(
                plan, store.next_version(plan.name), parallelism, choices
            )
            store.put(*candidates)
        _emit(
            [
                {"ref": candidate.ref.model_dump(), "changes": candidate.changes}
                for candidate in candidates
            ]
        )

    _command(action)


@app.command()
def validate(
    baseline: str,
    candidate: str,
    cases: Path,
    runtime: str = typer.Option(..., help="Trusted runtime factory, MODULE:FUNCTION."),
    gates: Path | None = None,
    repeats: int = 1,
    approve: bool = False,
    revalidates: str | None = None,
    registry: Path = RegistryPath,
) -> None:
    """Benchmark paired fixtures and optionally approve a passing candidate."""

    def action() -> None:
        suite = TypeAdapter(tuple[Case, ...]).validate_python(_read(cases))
        thresholds = _artifact(Gates, gates) if gates else Gates()
        with Registry(registry) as store:
            primary = store.get(_ref(baseline)).plan
            entry = store.get(_ref(candidate))
            if entry.status != "candidate":
                raise ValueError(f"cannot validate a {entry.status} revision")
            report = benchmark(primary, entry.plan, suite, _runtime(runtime), thresholds, repeats)
            updated = store.record(
                report, approve=approve, revalidates=_ref(revalidates) if revalidates else None
            )
        _emit(
            {
                "passed": report.passed,
                "status": updated.status,
                "report": report.model_dump(mode="json"),
            }
        )
        if not report.passed:
            raise typer.Exit(2)

    _command(action)


@app.command()
def enforce(
    ref: str,
    inputs: Path,
    runtime: str = typer.Option(..., help="Trusted runtime factory, MODULE:FUNCTION."),
    registry: Path = RegistryPath,
) -> None:
    """Execute an approved revision or its explicit approved fallback."""

    def action() -> None:
        payload = TypeAdapter(dict[str, JsonValue]).validate_python(_read(inputs))
        with Registry(registry) as store:
            _emit(store.enforce(_ref(ref), payload, _runtime(runtime)))

    _command(action)


@app.command()
def invalidate(
    change: Path | None = typer.Argument(None, help="JSON dependency change file."),
    previous: Path | None = None,
    current: Path | None = None,
    registry: Path = RegistryPath,
) -> None:
    """Record a change, diff version manifests or list pending jobs."""

    def action() -> None:
        if bool(previous) != bool(current) or (change and previous):
            raise ValueError("supply a change file or both --previous and --current")
        with Registry(registry) as store:
            if previous and current:
                manifest = TypeAdapter(dict[str, str])
                changes = detect_changes(
                    manifest.validate_python(_read(previous)),
                    manifest.validate_python(_read(current)),
                )
                jobs = store.invalidate(*changes)
            elif change:
                jobs = store.invalidate(_artifact(Change, change))
            else:
                jobs = store.pending_revalidation()
        _emit([job.model_dump(mode="json") for job in jobs])

    _command(action)


def comparison(report: Report) -> dict:
    baseline = report.baseline_metrics
    candidate = report.candidate_metrics
    return {
        "baseline": report.baseline.model_dump(),
        "candidate": report.candidate.model_dump(),
        "passed": report.passed,
        "baseline_metrics": baseline.model_dump() if baseline else None,
        "candidate_metrics": candidate.model_dump() if candidate else None,
        "deltas_candidate_minus_baseline": {
            key: getattr(candidate, key) - getattr(baseline, key)
            for key in (
                "mean_quality",
                "p95_ms",
                "mean_cost_usd",
                "mean_input_tokens",
                "mean_output_tokens",
            )
        }
        if baseline and candidate
        else None,
        "violations": report.violations,
        "cost_basis": "Provider-reported usage with adapter price estimates",
    }


@app.command()
def compare(ref: str, registry: Path = RegistryPath) -> None:
    """Compare measured paired metrics from a stored validation run."""

    def action() -> None:
        with Registry(registry) as store:
            report = store.get(_ref(ref)).report
        if report is None:
            raise ValueError("this revision has no stored validation report")
        _emit(comparison(report))

    _command(action)


if __name__ == "__main__":
    app()

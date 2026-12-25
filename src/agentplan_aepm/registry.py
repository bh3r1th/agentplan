"""Embedded DuckDB plan registry with immutable artifacts and lifecycle transitions."""

import json
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from time import time_ns
from typing import Literal

import duckdb
from pydantic import Field, JsonValue

from agentplan_aepm.ir import (
    Artifact,
    DependencyKind,
    Name,
    Plan,
    PlanRef,
    Version,
    canonical,
    digest,
)
from agentplan_aepm.runtime import (
    PreflightError,
    RunResult,
    Runtime,
    _context_names,
    _execute,
    _prepare,
    _PreparedRun,
    _snapshot,
)
from agentplan_aepm.validation import Report, _fallback_passes, policy_violations

Status = Literal["candidate", "approved", "rejected", "invalidated"]


class Change(Artifact):
    kind: DependencyKind
    name: Name
    version: str | None

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.name}"


def detect_changes(previous: Mapping[str, str], current: Mapping[str, str]) -> tuple[Change, ...]:
    """Diff complete version manifests. A missing key means a removed dependency."""
    changes = []
    for key in sorted(previous.keys() | current.keys()):
        if previous.get(key) != current.get(key):
            kind, sep, name = key.partition(":")
            if not sep:
                raise ValueError(f"invalid dependency key: {key}")
            changes.append(
                Change.model_validate({"kind": kind, "name": name, "version": current.get(key)})
            )
    return tuple(changes)


def refresh(plan: Plan, versions: Mapping[str, str], version: Version) -> Plan:
    """Rebind dependency versions on a new revision with the same declared contracts."""
    if version <= plan.version:
        raise ValueError("refreshed revisions must increase the plan version")
    data = plan.model_dump()
    for dep in data["dependencies"]:
        key = f"{dep['kind']}:{dep['name']}"
        if key not in versions:
            raise ValueError(f"cannot refresh a plan with a removed dependency: {key}")
        dep["version"] = versions[key]
    for spec in data["tools"]:
        key = f"tool:{spec['name']}"
        if key in versions:
            spec["version"] = versions[key]
    data.update(version=version, derived_from=plan.ref, changes=("refresh-dependencies",))
    return Plan.model_validate(data)


class WorkloadShift(Artifact):
    kind: Literal["workload"] = "workload"
    version: str

    @property
    def key(self) -> str:
        return f"workload:{self.version}"


class Revalidation(Artifact):
    plan: PlanRef
    scope: Literal["targeted", "broad"]
    change: Change | WorkloadShift
    resolved_by: PlanRef | None = None
    invalidated_at_ns: int = Field(default=0, ge=0)


class Entry(Artifact):
    plan: Plan
    status: Status
    report: Report | None = None
    approved_once: bool = False

    @property
    def ref(self) -> PlanRef:
        return self.plan.ref


class Registry:
    """A registry connection owned by the current process."""

    _open_lock = RLock()

    def __init__(self, path: Path | str = ":memory:") -> None:
        self._lock = RLock()
        with self._open_lock:
            self.db = duckdb.connect(str(path))
            try:
                self._initialize()
            except BaseException:
                self.db.close()
                raise

    def _initialize(self) -> None:
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS plans_v1 (
                name VARCHAR NOT NULL, version BIGINT NOT NULL, fingerprint VARCHAR NOT NULL,
                plan JSON NOT NULL, status VARCHAR NOT NULL, report JSON,
                approved_once BOOLEAN NOT NULL DEFAULT false, PRIMARY KEY (name, version)
            )
        """)
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS revalidation_v1 (
                name VARCHAR NOT NULL, version BIGINT NOT NULL,
                dependency VARCHAR NOT NULL, job JSON NOT NULL,
                PRIMARY KEY (name, version, dependency)
            )
        """)

        self.db.execute("""
            CREATE TABLE IF NOT EXISTS dependency_versions_v1 (
                dependency VARCHAR PRIMARY KEY, version VARCHAR
            )
        """)

    def _assert_current(self, plan: Plan, observed: Mapping[str, str]) -> None:
        deps = {dep.key: dep.version for dep in plan.dependencies}
        for key, version in self.db.execute(
            "SELECT dependency, version FROM dependency_versions_v1 ORDER BY dependency"
        ).fetchall():
            if (key in deps and deps[key] != version) or (
                not plan.coverage_complete and observed.get(key) != version
            ):
                raise PreflightError(f"registry dependency state has changed: {key}")

    def __enter__(self) -> "Registry":
        return self

    def __exit__(self, *exc: object) -> None:
        with self._lock:
            self.db.close()

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        with self._lock:
            self.db.begin()
            try:
                yield
            except BaseException:
                self.db.rollback()
                raise
            else:
                self.db.commit()

    def put(self, *plans: Plan) -> None:
        with self._transaction():
            for plan in plans:
                plan = Plan.model_validate_json(plan.model_dump_json())
                row = self.db.execute(
                    "SELECT fingerprint FROM plans_v1 WHERE name = ? AND version = ?",
                    [plan.name, plan.version],
                ).fetchone()
                if row:
                    if row[0] != plan.fingerprint:
                        raise ValueError(f"plan revision {plan.name}:{plan.version} is immutable")
                    continue
                self.db.execute(
                    """INSERT INTO plans_v1 (name, version, fingerprint, plan, status)
                       VALUES (?, ?, ?, ?, 'candidate')""",
                    [plan.name, plan.version, plan.fingerprint, plan.model_dump_json()],
                )

    @staticmethod
    def _entry(row: tuple[str, Status, str | None, bool, str]) -> Entry:
        plan_json, status, report_json, approved_once, fingerprint = row
        plan = Plan.model_validate_json(plan_json)
        if fingerprint != plan.fingerprint:
            raise ValueError(f"stored plan fingerprint mismatch: {plan.name}:{plan.version}")
        return Entry(
            plan=plan,
            status=status,
            report=Report.model_validate_json(report_json) if report_json else None,
            approved_once=approved_once,
        )

    def get(self, ref: PlanRef) -> Entry:
        with self._lock:
            row = self.db.execute(
                """SELECT plan, status, report, approved_once, fingerprint
                   FROM plans_v1 WHERE name=? AND version=?""",
                [ref.name, ref.version],
            ).fetchone()
        if row is None:
            raise KeyError(f"unknown plan {ref.name}:{ref.version}")
        return self._entry(row)

    def next_version(self, name: str) -> Version:
        with self._lock:
            row = self.db.execute(
                "SELECT coalesce(max(version), 0) + 1 FROM plans_v1 WHERE name=?", [name]
            ).fetchone()
        assert row is not None  # Aggregate queries return a single row.
        return row[0]

    def record(
        self, report: Report, *, approve: bool = False, revalidates: PlanRef | None = None
    ) -> Entry:
        report = Report.model_validate_json(report.model_dump_json())
        with self._transaction():
            candidate = self.get(report.candidate)
            baseline = self.get(report.baseline)
            if candidate.status != "candidate":
                raise ValueError(f"cannot validate a {candidate.status} revision")
            if (
                candidate.plan.fingerprint != report.candidate_digest
                or baseline.plan.fingerprint != report.baseline_digest
            ):
                raise ValueError("evidence does not match stored plan revisions")
            if report.passed and (
                not candidate.plan.executable or policy_violations(baseline.plan, candidate.plan)
            ):
                raise ValueError("candidate violates execution policy")
            status = ("approved" if approve else "candidate") if report.passed else "rejected"
            outstanding = None
            if status == "approved":
                for plan in (baseline.plan, candidate.plan):
                    if any(
                        report.runtime_versions.get(dep.key) != dep.version
                        for dep in plan.dependencies
                    ):
                        raise ValueError("evidence must match evaluated dependency versions")
                    if not _context_names(plan) <= report.context_digests.keys():
                        raise ValueError("evidence must cover evaluated context content")
                self._assert_current(baseline.plan, report.runtime_versions)
                self._assert_current(candidate.plan, report.runtime_versions)
                outstanding = self.db.execute(
                    """SELECT 1 FROM revalidation_v1 j JOIN plans_v1 p USING (name, version)
                       WHERE j.name=? AND p.approved_once
                       AND json_extract_string(j.job, '$.resolved_by') IS NULL LIMIT 1""",
                    [candidate.ref.name],
                ).fetchone()
                if outstanding and revalidates is None:
                    raise ValueError(
                        "approval requires explicit requalification of the invalidated deployment"
                    )
            if revalidates is not None:
                if not approve:
                    raise ValueError("resolving revalidation requires approval")
                if (
                    revalidates.name != candidate.ref.name
                    or revalidates.version >= candidate.ref.version
                ):
                    raise ValueError("revalidation must use a newer version of the same plan")
                jobs = [job for job in self.pending_revalidation() if job.plan == revalidates]
                if not jobs:
                    raise ValueError("no pending revalidation jobs for that revision")
                versions = {dep.key: dep.version for dep in candidate.plan.dependencies}
                if status == "approved":
                    previous = self.get(revalidates)
                    if outstanding and not previous.approved_once:
                        raise ValueError(
                            "requalification must target a previously approved revision"
                        )
                    if not report.validation_started_ns or any(
                        report.validation_started_ns <= job.invalidated_at_ns for job in jobs
                    ):
                        raise ValueError("requalification evidence must postdate the invalidation")
                    if policy_violations(
                        previous.plan,
                        candidate.plan,
                        revalidated=frozenset(job.change.key for job in jobs),
                    ):
                        raise ValueError(
                            "replacement violates the invalidated plan's execution policy"
                        )
                    if previous.report is not None and previous.approved_once:
                        old = previous.report
                        if old.scorer_id != report.scorer_id or any(
                            report.case_inputs.get(case) != fingerprint
                            for case, fingerprint in old.case_inputs.items()
                        ):
                            raise ValueError(
                                "requalification must retain the approved scorer and fixture inputs"
                            )
                        for field, bound in old.gates.model_dump().items():
                            if bound is None:
                                continue
                            current = getattr(report.gates, field)
                            relaxed = (
                                current < bound
                                if field == "min_quality"
                                else (current is None or current > bound)
                            )
                            if relaxed:
                                raise ValueError(
                                    f"requalification relaxed the approved gate: {field}"
                                )
                    for job in jobs:
                        if isinstance(job.change, WorkloadShift) and (
                            job.change.version not in report.case_inputs.values()
                        ):
                            raise ValueError("requalification must cover shifted workload input")
                        version = versions.get(job.change.key)
                        if version is not None and version != job.change.version:
                            raise ValueError(f"revalidation must account for {job.change.key}")
                        updated = job.model_copy(update={"resolved_by": candidate.ref})
                        self.db.execute(
                            """UPDATE revalidation_v1 SET job=?
                               WHERE name=? AND version=? AND dependency=?""",
                            [
                                updated.model_dump_json(),
                                job.plan.name,
                                job.plan.version,
                                job.change.key,
                            ],
                        )
            self.db.execute(
                "UPDATE plans_v1 SET status=?, report=?, approved_once=? WHERE name=? AND version=?",
                [
                    status,
                    report.model_dump_json(),
                    status == "approved",
                    candidate.ref.name,
                    candidate.ref.version,
                ],
            )
        return self.get(report.candidate)

    def invalidate(self, *changes: Change) -> tuple[Revalidation, ...]:
        jobs: dict[tuple[str, int, str], Revalidation] = {}
        with self._transaction():
            invalidated_at_ns = time_ns()
            for change in changes:
                self.db.execute(
                    """INSERT INTO dependency_versions_v1 VALUES (?, ?)
                       ON CONFLICT (dependency) DO UPDATE SET version=excluded.version""",
                    [change.key, change.version],
                )
            rows = self.db.execute(
                """SELECT plan, status, report, approved_once, fingerprint FROM plans_v1 p
                   WHERE status IN ('approved', 'candidate') OR (
                     status='invalidated' AND EXISTS (
                       SELECT 1 FROM revalidation_v1 j WHERE j.name=p.name AND j.version=p.version
                       AND json_extract_string(j.job, '$.resolved_by') IS NULL
                     )
                   ) ORDER BY name, version"""
            ).fetchall()
            for row in rows:
                entry = self._entry(row)
                deps = {dep.key: dep.version for dep in entry.plan.dependencies}
                for change in changes:
                    if change.key not in deps and entry.plan.coverage_complete:
                        continue
                    key = (entry.ref.name, entry.ref.version, change.key)
                    prior_row = self.db.execute(
                        """SELECT job FROM revalidation_v1
                           WHERE name=? AND version=? AND dependency=?""",
                        list(key),
                    ).fetchone()
                    prior = Revalidation.model_validate_json(prior_row[0]) if prior_row else None
                    if change.key in deps and deps[change.key] == change.version and prior is None:
                        continue
                    if prior is not None and prior.change == change and prior.invalidated_at_ns:
                        continue
                    job = Revalidation(
                        plan=entry.ref,
                        change=change,
                        scope="targeted" if entry.plan.coverage_complete else "broad",
                        invalidated_at_ns=invalidated_at_ns,
                    )
                    updated = self.db.execute(
                        """INSERT INTO revalidation_v1 VALUES (?, ?, ?, ?)
                           ON CONFLICT (name, version, dependency) DO UPDATE SET job=excluded.job
                           WHERE revalidation_v1.job::VARCHAR <> excluded.job::VARCHAR
                           RETURNING name""",
                        [*key, job.model_dump_json()],
                    ).fetchone()
                    if updated:
                        self.db.execute(
                            "UPDATE plans_v1 SET status='invalidated' WHERE name=? AND version=?",
                            [entry.ref.name, entry.ref.version],
                        )
                        jobs[key] = job
        return tuple(jobs.values())

    def observe_workload(
        self, ref: PlanRef, inputs: Mapping[str, JsonValue]
    ) -> Revalidation | None:
        """Trusted monitor signal. Keep only a digest and target this deployment."""
        return self._observe(ref, inputs, outside_only=True)

    def observe_window(
        self,
        ref: PlanRef,
        field: str,
        reference: Sequence[Mapping[str, JsonValue]],
        recent: Sequence[Mapping[str, JsonValue]],
        *,
        threshold: float,
    ) -> Revalidation | None:
        """Target a deployment when categorical total variation reaches the threshold."""
        if not reference or not recent or not 0 < threshold <= 1:
            raise ValueError("nonempty windows and a threshold in (0, 1] required")
        keys = set(self.get(ref).plan.inputs)

        def counts(rows: Sequence[Mapping[str, JsonValue]]) -> Counter[str]:
            if any(set(row) != keys or not isinstance(row.get(field), str) for row in rows):
                raise ValueError("expected matching inputs and a categorical string field")
            return Counter(str(row[field]) for row in rows)

        samples = [json.loads(canonical(dict(row))) for row in recent]
        before, after = counts(reference), counts(samples)
        # Positive probability gains sum to half the L1 distance.
        gains = {
            key: count * len(reference) - before[key] * len(samples) for key, count in after.items()
        }
        distance = sum(max(0, gain) for gain in gains.values()) / (len(reference) * len(samples))
        if distance < threshold:
            return None
        category = max(gains, key=lambda key: gains[key])
        representative = next(row for row in samples if row[field] == category)
        return self._observe(ref, representative, outside_only=False)

    def _observe(
        self, ref: PlanRef, inputs: Mapping[str, JsonValue], *, outside_only: bool
    ) -> Revalidation | None:
        sample = json.loads(canonical(dict(inputs)))
        with self._transaction():
            entry = self.get(ref)
            if not entry.approved_once or set(sample) != set(entry.plan.inputs):
                raise ValueError("expected a deployed revision and matching input keys")
            workload = entry.plan.workload
            if outside_only and (workload is None or workload.accepts(sample)):
                return None
            change = WorkloadShift(version=digest(sample))
            pending = [j for j in self.pending_revalidation() if j.plan == ref]
            if any(j.change == change for j in pending):
                return None
            if entry.status != "approved" and not pending:
                raise ValueError("deployment already superseded")
            job = Revalidation(
                plan=ref, change=change, scope="targeted", invalidated_at_ns=time_ns()
            )
            self.db.execute(
                "INSERT INTO revalidation_v1 VALUES (?, ?, ?, ?)",
                [ref.name, ref.version, change.key, job.model_dump_json()],
            )
            self.db.execute(
                "UPDATE plans_v1 SET status='invalidated' WHERE name=? AND version=?",
                [ref.name, ref.version],
            )
            return job

    def pending_revalidation(self) -> tuple[Revalidation, ...]:
        with self._lock:
            rows = self.db.execute(
                """SELECT job FROM revalidation_v1
                   WHERE json_extract_string(job, '$.resolved_by') IS NULL
                   ORDER BY name, version, dependency"""
            ).fetchall()
        return tuple(Revalidation.model_validate_json(row[0]) for row in rows)

    def revalidation_targets(self, portfolio: tuple[PlanRef, ...]) -> tuple[PlanRef, ...]:
        """Select affected deployments, or the entire portfolio when coverage is uncertain."""
        jobs = [job for job in self.pending_revalidation() if job.plan in portfolio]
        if any(job.scope == "broad" for job in jobs):
            return portfolio
        affected = {job.plan for job in jobs}
        return tuple(ref for ref in portfolio if ref in affected)

    def enforce(self, ref: PlanRef, inputs: Mapping[str, JsonValue], runtime: Runtime) -> RunResult:
        """Admit an approved snapshot, then execute outside the registry transaction."""
        runtime = _snapshot(runtime)
        inputs = json.loads(canonical(dict(inputs)))

        def admit(entry: Entry) -> _PreparedRun:
            if entry.status != "approved":
                raise PreflightError(f"revision status is {entry.status}")
            report = entry.report
            if (
                report is None
                or not report.passed
                or report.candidate != entry.ref
                or (report.candidate_digest != entry.plan.fingerprint)
            ):
                raise PreflightError("approved revision has no matching evaluation evidence")
            self._assert_current(entry.plan, runtime.versions)
            return _prepare(entry.plan, inputs, runtime, report.context_digests)

        with self._transaction():
            entry = self.get(ref)
            try:
                prepared = admit(entry)
            except PreflightError:
                if not entry.approved_once or entry.plan.fallback is None:
                    raise
                try:
                    fallback = self.get(entry.plan.fallback)
                except KeyError as error:
                    raise PreflightError("explicit fallback is unavailable") from error
                if fallback.status != "approved" or policy_violations(entry.plan, fallback.plan):
                    raise PreflightError(
                        "explicit fallback is unavailable or expands the plan policy"
                    )
                if (
                    entry.report is None
                    or fallback.report is None
                    or not _fallback_passes(entry.report, fallback.report)
                ):
                    raise PreflightError("explicit fallback lacks evidence under the primary gates")
                if entry.plan.workload and fallback.plan.workload is None:
                    raise PreflightError("explicit fallback requires workload eligibility")
                prepared = admit(fallback)
        return _execute(prepared)

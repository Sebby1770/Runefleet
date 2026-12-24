"""Paired workflow experiments backed by ordinary, durable Studio runs."""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .blueprint_api import BlueprintStore
from .deployments import _candidates
from .runstore import RunConflict, RunStore, digest
from .test_lab import GradeRequest, _find_suite, _observed, _report_in
from .workflow_tests import Case, Suite, _grade
from .workspace import Identity, StudioSettings

if TYPE_CHECKING:
    from .durable import RunWorker

_SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_experiments (
    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, name TEXT, author TEXT, created REAL NOT NULL,
    baseline_id TEXT NOT NULL, candidate_id TEXT NOT NULL, suite_id TEXT NOT NULL,
    suite_version INTEGER NOT NULL, repeats INTEGER NOT NULL, total INTEGER NOT NULL,
    max_latency_ms INTEGER, max_cost_usd REAL, report_id TEXT,
    request_hash TEXT NOT NULL, signature TEXT NOT NULL, UNIQUE(workspace,request_hash)
);
CREATE INDEX IF NOT EXISTS experiments_latest ON studio_experiments(workspace,created DESC);
CREATE TABLE IF NOT EXISTS studio_experiment_trials (
    experiment_id TEXT NOT NULL REFERENCES studio_experiments(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    run_id TEXT UNIQUE NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
    PRIMARY KEY(experiment_id,position)
);
CREATE TRIGGER IF NOT EXISTS experiment_expiry AFTER DELETE ON studio_experiment_trials
WHEN NOT EXISTS (SELECT 1 FROM studio_experiment_trials WHERE experiment_id=OLD.experiment_id)
BEGIN
    UPDATE studio_experiments SET name=NULL,author=NULL,report_id=NULL WHERE id=OLD.experiment_id;
END;
"""

# Keep the signature after retention cleanup so a retry never starts new billable work.
_VISIBLE = """
    SELECT e.*, b.version AS baseline_version, c.version AS candidate_version,
           c.blueprint_id, c.definition AS workflow, s.definition AS suite
    FROM studio_experiments e
    JOIN studio_blueprints b ON b.workspace=e.workspace AND b.workflow_id=e.baseline_id
    JOIN studio_blueprints c ON c.workspace=e.workspace AND c.workflow_id=e.candidate_id
    JOIN studio_test_suites s ON s.workspace=e.workspace AND s.id=e.suite_id AND s.version=e.suite_version
    WHERE e.workspace=? AND e.name IS NOT NULL AND EXISTS (
        SELECT 1 FROM studio_experiment_trials t JOIN workflow_runs w ON w.id=t.run_id
        WHERE t.experiment_id=e.id AND w.workspace=e.workspace AND (w.finished IS NULL OR w.finished>=?)
    )
"""
_WORKFLOW = Annotated[str, Field(pattern=r"^bp-[a-f0-9]{32}-v[1-9][0-9]{0,9}$")]
_SIDES = ("baseline", "candidate")


class CreateExperiment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=80, pattern=r"^[^\r\n]+$")
    baseline_id: _WORKFLOW
    candidate_id: _WORKFLOW
    suite_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    suite_version: int = Field(ge=1, le=2**31 - 1)
    repeats: int = Field(default=1, ge=1, le=3)
    max_latency_ms: int | None = Field(default=None, ge=1, le=86_400_000)
    max_cost_usd: float | None = Field(default=None, gt=0, le=1_000_000)
    request_key: str = Field(min_length=1, max_length=160, pattern=r"^\S+$")

    @model_validator(mode="after")
    def validate_pair(self) -> CreateExperiment:
        if self.baseline_id == self.candidate_id:
            raise ValueError("Compare two different versions.")
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("Name the experiment.")
        return self


def _allowed(settings: StudioSettings, row: sqlite3.Row) -> bool:
    return all(settings.workflow_allowed(row["workspace"], row[side + "_id"]) for side in _SIDES)


def _lookup(
    db: sqlite3.Connection, settings: StudioSettings, scope: str, key: str, cutoff: float
) -> sqlite3.Row:
    row = db.execute(_VISIBLE + " AND e.id=?", (scope, cutoff, key)).fetchone()
    if row is None or not _allowed(settings, row):
        raise HTTPException(404, "Experiment unavailable or expired.")
    return row


def _sum_cost(prices: list) -> float | None:
    if not prices or not all(type(p) in (int, float) and 0 <= p <= 2**53 - 1 for p in prices):
        return None
    return float(sum(Decimal(str(p)) for p in prices))


def _trial(
    row: sqlite3.Row | None, case: Case, limits: sqlite3.Row | None, settings: StudioSettings
) -> dict[str, Any]:
    trial: dict[str, Any] = {
        "run_id": row["id"] if row else None,
        "status": row["status"] if row else "expired",
        "duration_ms": None,
        "cost_usd": None,
        "tokens": 0,
        "passed": None,
        "reasons": [],
        "checks": [],
    }
    if not row or row["status"] not in ("completed", "failed"):
        return trial
    state = json.loads(row["snapshot"])
    nodes = state["nodes"].values()
    cost = _sum_cost([n.get("cost_usd") for n in nodes])
    elapsed = None
    if row["began"] is not None:
        elapsed = round(1000 * max(0, row["finished"] - row["began"]), 3)
    trial.update(duration_ms=elapsed, cost_usd=cost, tokens=sum(n.get("tokens", 0) for n in nodes))
    # Redacted evidence is compared using exactly the same rules as Test lab.
    reasons = trial["reasons"]
    if state["prompt"] != case.prompt:
        reasons.append("Recorded input differs from the test case.")
    else:
        result = _grade(Suite(name="Trial", cases=[case]), [_observed(state)])["cases"][0]
        if row["status"] == "failed":
            reasons.append("Execution failed")
        for check in result["checks"]:
            if not check["passed"]:
                reasons.append(check["reason"])
            check["node"] = settings.redact(check["node"])
            if check["actual"] is not None:
                actual = settings.redact(check["actual"])
                check.update(
                    actual=actual[:2000], truncated=check["truncated"] or len(actual) > 2000
                )
            check["value"] = settings.redact(check["value"])
        trial["checks"] = result["checks"]
    if limits is not None:
        if limits["max_latency_ms"] is not None:
            if elapsed is None:
                reasons.append("Latency unavailable")
            elif elapsed > limits["max_latency_ms"]:
                reasons.append("Latency limit exceeded")
        if limits["max_cost_usd"] is not None:
            if cost is None:
                reasons.append("Cost unavailable")
            elif cost > limits["max_cost_usd"]:
                reasons.append("Cost limit exceeded")
    trial["passed"] = not reasons
    return trial


def _change(case: dict) -> str:
    trials = case["baseline"] + case["candidate"]
    if any(t["status"] in ("queued", "running") for t in trials):
        return "pending"
    if any(t["passed"] is None for t in trials):
        return "incomplete"
    if any(len({t["passed"] for t in case[side]}) > 1 for side in _SIDES):
        return "flaky"
    before, after = (case[side][0]["passed"] for side in _SIDES)
    return "unchanged" if before == after else "improvement" if after else "regression"


def _stats(cases: list[dict], side: str) -> dict:
    trials = [t for case in cases for t in case[side] if t["passed"] is not None]
    passed = sum(t["passed"] for t in trials)
    durations = sorted(
        t["duration_ms"]
        for t in trials
        if t["status"] == "completed" and t["duration_ms"] is not None
    )
    checks = [check for t in trials for check in t["checks"]]
    return {
        "passed": passed,
        "evaluated": len(trials),
        "pass_pct": round(passed * 100 / len(trials), 2) if trials else None,
        "p95_ms": durations[math.ceil(0.95 * len(durations)) - 1] if durations else None,
        "cost_usd": _sum_cost([t["cost_usd"] for t in trials]),
        "tokens": sum(t["tokens"] for t in trials),
        "checks_passed": sum(c["passed"] for c in checks),
        "checks_total": len(checks),
    }


def _evaluate(
    db: sqlite3.Connection,
    settings: StudioSettings,
    row: sqlite3.Row,
    cutoff: float,
    *,
    detail: bool,
) -> dict[str, Any]:
    suite = Suite.model_validate_json(row["suite"])
    cases: list[dict] = [
        {
            "name": settings.redact(c.name),
            "prompt": settings.redact(c.prompt),
            "baseline": [],
            "candidate": [],
        }
        for c in suite.cases
    ]
    rows = db.execute(
        """SELECT t.position,w.id,w.status,w.began,w.finished,
                  CASE WHEN w.status IN ('completed','failed') THEN w.snapshot END AS snapshot
           FROM studio_experiment_trials t JOIN workflow_runs w ON w.id=t.run_id
           WHERE t.experiment_id=? AND w.workspace=? AND (w.finished IS NULL OR w.finished>=?)
           ORDER BY t.position""",
        (row["id"], row["workspace"], cutoff),
    )
    # Consume snapshots one at a time. Missing slots retain their paired positions.
    counts: Counter[str] = Counter()
    result = next(rows, None)
    for position in range(row["total"]):
        run = result if result and result["position"] == position else None
        index = position // 2 % len(cases)
        side = _SIDES[position % 2]
        trial = _trial(run, suite.cases[index], row if side == "candidate" else None, settings)
        cases[index][side].append(trial)
        counts[trial["status"]] += 1
        if run:
            result = next(rows, None)

    for case in cases:
        case["change"] = _change(case)
    changes = Counter(c["change"] for c in cases)
    finished = row["total"] - counts["queued"] - counts["running"]
    reasons: list[str] = []
    if finished < row["total"]:
        status = "queued" if counts["queued"] == row["total"] else "running"
        verdict = "pending"
    else:
        status = (
            "expired" if counts["expired"] else "cancelled" if counts["cancelled"] else "completed"
        )
        if counts["expired"]:
            reasons.append("Experiment evidence has expired.")
        if counts["cancelled"]:
            reasons.append("One or more trials were cancelled.")
        for case in cases:
            for t in case["candidate"]:
                reasons.extend(t["reasons"])
        reasons = list(dict.fromkeys(reasons))
        verdict = "hold" if reasons else "pass"
    return {
        **{
            k: counts[k]
            for k in ("queued", "running", "completed", "failed", "cancelled", "expired")
        },
        "finished": finished,
        "status": status,
        "verdict": verdict,
        "reasons": reasons,
        "regressions": changes["regression"],
        "improvements": changes["improvement"],
        "flaky": changes["flaky"],
        "baseline": _stats(cases, "baseline"),
        "candidate": _stats(cases, "candidate"),
        **({"cases": cases} if detail else {}),
    }


def _response(settings: StudioSettings, row: sqlite3.Row, result: dict) -> dict[str, Any]:
    return {
        **{
            k: row[k]
            for k in (
                "id",
                "created",
                "baseline_id",
                "candidate_id",
                "suite_id",
                "suite_version",
                "repeats",
                "max_latency_ms",
                "max_cost_usd",
                "total",
                "blueprint_id",
                "baseline_version",
                "candidate_version",
            )
        },
        "name": settings.redact(row["name"]),
        "author": settings.redact(row["author"]),
        "workflow_name": settings.redact(json.loads(row["workflow"])["name"]),
        "suite_name": settings.redact(json.loads(row["suite"])["name"]),
        "report_id": row["report_id"] if result["verdict"] == "pass" else None,
        **result,
    }


def _experiment(
    db: sqlite3.Connection, settings: StudioSettings, row: sqlite3.Row, since: float
) -> dict:
    return _response(settings, row, _evaluate(db, settings, row, since, detail=True))


class _Summaries:
    """Keep compact, immutable results for frequent searches within one Studio app.

    No run evidence, labels, author names or report links enter the cache. Only
    fully retained terminal runs qualify. All other cases are evaluated afresh.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.results: dict[tuple[str, str], dict] = {}

    def read(
        self, db: sqlite3.Connection, settings: StudioSettings, row: sqlite3.Row, since: float
    ) -> dict:
        key = (row["workspace"], row["id"])
        with self.lock:
            prior = self.results.get(key)
        if prior is not None:
            retained = db.execute(
                """SELECT count(*) FROM studio_experiment_trials t JOIN workflow_runs w ON w.id=t.run_id
                   WHERE t.experiment_id=? AND w.workspace=? AND w.finished>=?""",
                (row["id"], row["workspace"], since),
            ).fetchone()[0]
            if retained == row["total"]:
                return _response(settings, row, prior)
        result = _evaluate(db, settings, row, since, detail=False)
        if result["verdict"] != "pending" and not result["expired"]:
            with self.lock:
                if len(self.results) >= 120:
                    self.results.pop(next(iter(self.results)))
                self.results[key] = result
        return _response(settings, row, result)


def _admit(
    db: sqlite3.Connection,
    store: RunStore,
    blueprints: BlueprintStore,
    person: Identity,
    request: CreateExperiment,
    limit: int,
) -> str:
    scope = person.workspace
    request_hash = digest(request.request_key)
    signature = digest([person.user, request.model_dump()])
    prior = db.execute(
        "SELECT id,signature FROM studio_experiments WHERE workspace=? AND request_hash=?",
        (scope, request_hash),
    ).fetchone()
    if prior:
        if prior["signature"] != signature:
            raise RunConflict("The experiment key belongs to different inputs.")
        return prior["id"]

    row = _find_suite(db, scope, request.suite_id, request.suite_version)
    suite = Suite.model_validate_json(row["definition"])
    total = 2 * request.repeats * len(suite.cases)
    if total > limit:
        raise HTTPException(422, f"Use at most {limit} runs across both versions.")
    settings = store.settings
    values = [request.name, suite.name]
    for case in suite.cases:
        values.extend((case.name, case.prompt))
        for check in case.checks:
            values.extend((check.node, check.value))
    if any(settings.redact(v) != v for v in values):
        raise HTTPException(422, "Remove sensitive values before starting an experiment.")

    versions = []
    for workflow_id in (request.baseline_id, request.candidate_id):
        if not settings.workflow_allowed(scope, workflow_id):
            raise KeyError(workflow_id)
        entry, _ = blueprints.resolve(scope, workflow_id)
        if entry["blueprint_id"] != row["blueprint_id"]:
            raise HTTPException(
                422, "Choose two versions of the workflow that owns this test suite."
            )
        versions.append(entry)

    key = uuid4().hex
    db.execute(
        """INSERT INTO studio_experiments
           (id,workspace,name,author,created,baseline_id,candidate_id,suite_id,suite_version,
            repeats,max_latency_ms,max_cost_usd,total,request_hash,signature)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            key,
            scope,
            request.name,
            person.user,
            time.time(),
            request.baseline_id,
            request.candidate_id,
            request.suite_id,
            request.suite_version,
            request.repeats,
            request.max_latency_ms,
            request.max_cost_usd,
            total,
            request_hash,
            signature,
        ),
    )
    for position in range(total):
        # Interleave the same prompt on both versions, then repeat the full suite.
        case = suite.cases[position // 2 % len(suite.cases)]
        state = store.create_in(
            db, person, versions[position % 2], case.prompt, f"experiment {key} {position}"
        )
        db.execute(
            "INSERT INTO studio_experiment_trials(experiment_id,position,run_id) VALUES(?,?,?)",
            (key, position, state["id"]),
        )
    settings.audit(db, person, "experiment.created", key)
    return key


def mount_experiments(
    app: Any,
    settings: StudioSettings,
    authorize: Callable,
    worker: RunWorker,
    blueprints: BlueprintStore,
) -> None:
    store = worker.store
    with store.connect() as db:
        db.executescript(_SCHEMA)
    router = APIRouter(prefix="/studio/api/experiments")
    viewer = Depends(authorize("viewer"))
    operator = Depends(authorize("operator"))
    limit = min(32, settings.max_active * 8)
    summaries = _Summaries()

    def cutoff() -> float:
        return time.time() - settings.retention_days * 86400

    def enqueue(person: Identity, request: CreateExperiment) -> dict:
        with store.connect(write=True) as db:
            key = _admit(db, store, blueprints, person, request, limit)
            since = cutoff()
            row = _lookup(db, settings, person.workspace, key, since)
            return _experiment(db, settings, row, since)

    @router.post("", status_code=202)
    async def submit(request: CreateExperiment, person: Identity = operator) -> dict:
        try:
            result = await asyncio.to_thread(enqueue, person, request)
        except KeyError:
            raise HTTPException(404, "Workflow unavailable.") from None
        except RunConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except OverflowError as exc:
            raise HTTPException(429, "The queue is full. No trials started. Retry later.") from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        worker.start()
        return result

    @router.get("")
    def index(person: Identity = viewer) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            since = cutoff()
            recent = db.execute(
                _VISIBLE + " ORDER BY e.created DESC LIMIT 30", (person.workspace, since)
            )
            return {
                "limit": limit,
                "experiments": [
                    summaries.read(db, settings, row, since)
                    for row in recent
                    if _allowed(settings, row)
                ],
            }

    @router.get("/{experiment_id}")
    def detail(experiment_id: str, person: Identity = viewer) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            since = cutoff()
            row = _lookup(db, settings, person.workspace, experiment_id, since)
            return _experiment(db, settings, row, since)

    @router.get("/{experiment_id}/brief")
    def brief(experiment_id: str, person: Identity = viewer) -> dict[str, str]:
        from runefleet.client import Experiment
        from runefleet.experiment import render_brief

        return {"html": render_brief(Experiment.model_validate(detail(experiment_id, person)))}

    @router.post("/{experiment_id}/cancel")
    def cancel(experiment_id: str, person: Identity = operator) -> dict:
        with store.connect(write=True) as db:
            since = cutoff()
            row = _lookup(db, settings, person.workspace, experiment_id, since)
            active = db.execute(
                """SELECT w.id FROM studio_experiment_trials t JOIN workflow_runs w ON w.id=t.run_id
                   WHERE t.experiment_id=? AND w.workspace=? AND w.status IN ('queued','running')""",
                (experiment_id, person.workspace),
            ).fetchall()
            for run in active:
                store.cancel_in(db, person, run["id"])
            if active:
                settings.audit(db, person, "experiment.cancelled", experiment_id)
            return _experiment(db, settings, row, since)

    @router.post("/{experiment_id}/report", status_code=201)
    def report(experiment_id: str, person: Identity = operator) -> dict:
        # Keep the verdict, exact runs, server grading and report link in one transaction.
        with store.connect(write=True) as db:
            since = cutoff()
            row = _lookup(db, settings, person.workspace, experiment_id, since)
            data = _experiment(db, settings, row, since)
            if data["verdict"] != "pass":
                raise HTTPException(
                    409, "The candidate must pass every trial before creating a report."
                )
            if row["report_id"]:
                return {"report_id": row["report_id"]}
            request = GradeRequest(
                workflow_id=row["candidate_id"],
                suite_id=row["suite_id"],
                suite_version=row["suite_version"],
                run_ids=[c["candidate"][0]["run_id"] for c in data["cases"]],
            )
            saved = _report_in(db, settings, person, request, since)
            if not _candidates(db, blueprints, person.workspace, saved["id"]):
                raise HTTPException(
                    409,
                    "The test suite or workflow has changed. Run a new experiment with current versions.",
                )
            db.execute(
                "UPDATE studio_experiments SET report_id=? WHERE id=?", (saved["id"], experiment_id)
            )
            settings.audit(db, person, "experiment.report", experiment_id)
            return {"report_id": saved["id"]}

    app.include_router(router)

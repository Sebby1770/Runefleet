"""Test-gated, workspace-scoped aliases for immutable Builder workflows."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Callable, Iterator
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .blueprint_api import BlueprintStore, _entry
from .blueprints import Blueprint
from .runstore import RunConflict, RunStore, _public, digest
from .studio import StudioRunRequest
from .test_lab import _VISIBLE
from .workspace import Identity, StudioSettings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_deployments (
    workspace TEXT NOT NULL, name TEXT NOT NULL, revision INTEGER NOT NULL,
    action TEXT NOT NULL, target_revision INTEGER, paused INTEGER NOT NULL,
    created REAL NOT NULL, author TEXT NOT NULL,
    request_hash TEXT NOT NULL, signature TEXT NOT NULL,
    report_id TEXT NOT NULL, candidate TEXT NOT NULL, catalog_revision TEXT NOT NULL,
    PRIMARY KEY (workspace, name, revision),
    UNIQUE (workspace, name, request_hash)
);
CREATE TABLE IF NOT EXISTS studio_deployment_runs (
    workspace TEXT NOT NULL, name TEXT NOT NULL, revision INTEGER NOT NULL,
    request_hash TEXT NOT NULL, run_id TEXT NOT NULL UNIQUE,
    PRIMARY KEY (workspace, name, request_hash),
    FOREIGN KEY (workspace, name, revision) REFERENCES studio_deployments
);
"""

# Pick the latest report *before* checking the verdict. An older pass cannot
# hide a newer failure. The test runs must all use the same engine revision.
_CANDIDATES = """
SELECT b.*, s.definition AS suite, r.summary, MIN(w.catalog_revision) AS tested_revision,
       COUNT(*) AS evidence_count
FROM studio_test_reports AS r
JOIN studio_blueprints AS b ON b.workspace=r.workspace AND b.workflow_id=r.workflow_id
JOIN studio_test_suites AS s ON s.workspace=r.workspace AND s.id=r.suite_id
    AND s.version=r.suite_version AND s.blueprint_id=b.blueprint_id
JOIN studio_test_evidence AS e ON e.report_id=r.id
JOIN workflow_runs AS w ON w.id=e.run_id AND w.workspace=r.workspace
    AND w.workflow_id=r.workflow_id AND w.status='completed' AND w.finished>=?
WHERE r.workspace=? AND (? IS NULL OR r.id=?)
    AND NOT EXISTS (
        SELECT 1 FROM studio_test_suites newer WHERE newer.workspace=s.workspace
        AND newer.id=s.id AND newer.version>s.version
    )
    AND NOT EXISTS (
        SELECT 1 FROM studio_test_reports newer WHERE newer.workspace=r.workspace
        AND newer.workflow_id=r.workflow_id AND newer.suite_id=r.suite_id
        AND newer.suite_version=r.suite_version
        AND (newer.created, newer.rowid)>(r.created, r.rowid)
    )
GROUP BY r.id
HAVING MIN(w.catalog_revision)=MAX(w.catalog_revision)
ORDER BY r.created DESC, r.id
"""
# A new report can regrade old runs. Compare actual execution order per case,
# including failures in reports whose other cases passed. Never read run outputs.
_LATER_CASES = """
SELECT e.position, r.verdicts
FROM studio_test_reports AS r
JOIN studio_test_evidence AS e ON e.report_id=r.id
JOIN workflow_runs AS w ON w.id=e.run_id AND w.workspace=r.workspace
    AND w.workflow_id=r.workflow_id
JOIN studio_test_evidence AS chosen ON chosen.report_id=? AND chosen.position=e.position
JOIN workflow_runs AS tested ON tested.id=chosen.run_id
WHERE r.workspace=? AND r.suite_id=? AND r.suite_version=? AND r.workflow_id=?
    AND (w.finished, w.rowid)>(tested.finished, tested.rowid)
"""
_REVISIONS = (
    """
SELECT d.*, EXISTS (SELECT 1 """
    + _VISIBLE
    + """ AND r.id=d.report_id) AS report_available
FROM studio_deployments AS d WHERE d.workspace=?
"""
)

_Name = Annotated[str, Path(max_length=48, pattern=r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")]
_Key = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^\S+$")]


class DeploymentChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["promote", "rollback", "pause", "resume"]
    base_revision: int = Field(ge=0, le=2**31 - 1)
    request_key: _Key
    report_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    launch_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    target_revision: int | None = Field(default=None, ge=1, le=2**31 - 1)

    @model_validator(mode="after")
    def validate_target(self) -> DeploymentChange:
        if (self.action == "promote") != bool(self.report_id):
            raise ValueError("Only promotion requires a test report.")
        if self.launch_token and (self.action != "promote" or self.base_revision == 0):
            raise ValueError("Only an existing endpoint promotion can use a launch token.")
        if (self.action == "rollback") != bool(self.target_revision):
            raise ValueError("Only rollback requires an earlier promotion.")
        return self


class DeploymentRun(StudioRunRequest):
    request_key: _Key
    expected_revision: int | None = Field(default=None, ge=1, le=2**31 - 1, strict=True)


def _cutoff(settings: StudioSettings) -> float:
    return time.time() - settings.retention_days * 86400


def _candidates(
    db: sqlite3.Connection, blueprints: BlueprintStore, scope: str, report_id: str | None = None
) -> list[dict]:
    """Return server-graded reports for which every pinned profile is still available."""
    return [
        candidate for candidate, issue in _graded(db, blueprints, scope, report_id) if not issue
    ]


def _graded(
    db: sqlite3.Connection, blueprints: BlueprintStore, scope: str, report_id: str | None
) -> Iterator[tuple[dict, str | None]]:
    """Share eligibility and specific failure reasons with launch preflight."""
    settings = blueprints.settings
    rows = db.execute(_CANDIDATES, (_cutoff(settings), scope, report_id, report_id))
    for row in rows:
        if not settings.workflow_allowed(scope, row["workflow_id"]):
            continue
        summary = json.loads(row["summary"])
        entry = _entry(row)
        candidate = _candidate(row, entry, summary)
        if summary["failed"]:
            yield (
                candidate,
                f"{summary['failed']} of {summary['total']} test cases failed. Fix and retest.",
            )
            continue
        if summary["total"] != row["evidence_count"]:
            yield candidate, "Some completed test runs are unavailable. Rerun the full suite."
            continue
        try:
            blueprints.profiles(scope).require(Blueprint.model_validate_json(row["definition"]))
        except ValueError:
            yield (
                candidate,
                "A pinned agent profile is unavailable. Restore it or test a new version.",
            )
            continue
        if digest(entry) != row["tested_revision"]:
            yield candidate, "The workflow engine changed. Rerun the suite on this engine."
            continue
        later = db.execute(
            _LATER_CASES,
            (
                summary["id"],
                scope,
                summary["suite_id"],
                summary["suite_version"],
                row["workflow_id"],
            ),
        )
        if any(not json.loads(case["verdicts"])[case["position"]]["passed"] for case in later):
            yield candidate, "A later test execution failed. Rerun the failing case before grading."
            continue
        yield candidate, None


def _candidate(row: sqlite3.Row, entry: dict, summary: dict) -> dict:
    return {
        "blueprint_id": row["blueprint_id"],
        "workflow_name": entry["name"],
        "suite_name": json.loads(row["suite"])["name"],
        "requires_agents": any(n["operation"] == "agent" for n in entry["nodes"]),
        "report_id": summary["id"],
        "tested_at": summary["created"],
        **{
            key: summary[key]
            for key in (
                "workflow_id",
                "workflow_version",
                "suite_id",
                "suite_version",
                "passed",
                "total",
                "checks_passed",
                "checks_total",
            )
        },
    }


def _revision(row: sqlite3.Row) -> dict:
    return {
        **json.loads(row["candidate"]),
        **{
            key: row[key]
            for key in ("name", "revision", "action", "author", "created", "target_revision")
        },
        "paused": bool(row["paused"]),
        "report_available": bool(row["report_available"]),
    }


def _resolve(blueprints: BlueprintStore, scope: str, row: sqlite3.Row) -> dict:
    workflow_id = json.loads(row["candidate"])["workflow_id"]
    if not blueprints.settings.workflow_allowed(scope, workflow_id):
        raise HTTPException(404, "Workflow unavailable.")
    entry, _ = blueprints.resolve(scope, workflow_id)
    if digest(entry) != row["catalog_revision"]:
        raise RunConflict("The workflow engine changed. Test and promote a fresh report.")
    return entry


def _change(
    db: sqlite3.Connection,
    blueprints: BlueprintStore,
    person: Identity,
    name: str,
    request: DeploymentChange,
) -> dict:
    settings = blueprints.settings
    if settings.redact(name) != name:
        raise HTTPException(422, "Remove sensitive values from the endpoint name.")
    scope = person.workspace
    request_hash = digest(request.request_key)
    # Keep retries issued before launch control compatible.
    fields = request.model_dump()
    if request.launch_token is None:
        del fields["launch_token"]
    signature = digest([person.user, fields])
    params = (scope, _cutoff(settings), scope, name)
    query = _REVISIONS + " AND d.name=?"
    prior = db.execute(query + " AND d.request_hash=?", (*params, request_hash)).fetchone()
    if prior:
        if prior["signature"] != signature:
            raise RunConflict("This request key belongs to another change.")
        return _revision(prior)

    head = db.execute(query + " ORDER BY d.revision DESC LIMIT 1", params).fetchone()
    if not head and request.action != "promote":
        raise HTTPException(404, "Deployment unavailable.")
    if request.base_revision != (head["revision"] if head else 0):
        raise RunConflict("Deployment changed. Refresh before making a new change.")
    paused = bool(head and head["paused"])
    if request.action == "promote":
        candidates = _candidates(db, blueprints, scope, request.report_id)
        if not candidates:
            raise RunConflict("Run the current suite and promote its latest passing report.")
        candidate = candidates[0]
        if head:
            previous = json.loads(head["candidate"])
            if candidate["suite_id"] != previous["suite_id"]:
                raise RunConflict("Use a report from this endpoint's original test suite.")
            if candidate["report_id"] == head["report_id"]:
                raise RunConflict("This report is already deployed.")
            from .launches import enforce

            enforce(db, blueprints, person, head, candidate, request.launch_token)
        entry, _ = blueprints.resolve(scope, candidate["workflow_id"])
        catalog_revision = digest(entry)
    else:
        source = head
        if request.action == "rollback":
            source = db.execute(
                query + " AND d.revision=? AND d.action='promote'",
                (*params, request.target_revision),
            ).fetchone()
            if not source or source["report_id"] == head["report_id"]:
                raise RunConflict("Select a different, previous promotion.")
        else:
            if paused == (request.action == "pause"):
                raise RunConflict("The endpoint is already in that state.")
            paused = request.action == "pause"
        # Pausing must work even after the host removes an agent.
        if request.action != "pause":
            _resolve(blueprints, scope, source)
        candidate = json.loads(source["candidate"])
        catalog_revision = source["catalog_revision"]

    revision = request.base_revision + 1
    db.execute(
        """INSERT INTO studio_deployments
            (workspace,name,revision,action,target_revision,paused,created,author,
             request_hash,signature,report_id,candidate,catalog_revision)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            scope,
            name,
            revision,
            request.action,
            request.target_revision,
            paused,
            time.time(),
            person.user,
            request_hash,
            signature,
            candidate["report_id"],
            json.dumps(candidate),
            catalog_revision,
        ),
    )
    settings.audit(db, person, f"deployment.{request.action}", f"{name}@{revision}")
    return _revision(db.execute(query + " AND d.revision=?", (*params, revision)).fetchone())


def _admit(
    db: sqlite3.Connection,
    store: RunStore,
    person: Identity,
    name: str,
    revision: int,
    entry: dict,
    prompt: str,
    request_hash: str,
) -> dict:
    """Record the resolved endpoint alongside a direct or scheduled durable run."""
    # Whitespace keeps this private run key out of the public API's key space.
    state = store.create_in(db, person, entry, prompt, "deployment " + uuid4().hex)
    db.execute(
        """INSERT INTO studio_deployment_runs
           (workspace,name,revision,request_hash,run_id) VALUES (?,?,?,?,?)""",
        (person.workspace, name, revision, request_hash, state["id"]),
    )
    store.settings.audit(db, person, "deployment.run", f"{name}@{revision}/{state['id']}")
    return state


def _submit(
    store: RunStore,
    blueprints: BlueprintStore,
    person: Identity,
    name: str,
    request: DeploymentRun,
) -> dict:
    scope = person.workspace
    request_hash = digest(request.request_key)
    # Serialize alias resolution with promotions and admission. A retry returns
    # the original run even if the endpoint has since changed or been paused.
    with store.connect(write=True) as db:
        prior = db.execute(
            """SELECT d.revision AS deployment_revision, w.* FROM studio_deployment_runs AS d
               LEFT JOIN workflow_runs AS w ON w.workspace=d.workspace AND w.id=d.run_id
               WHERE d.workspace=? AND d.name=? AND d.request_hash=?""",
            (scope, name, request_hash),
        ).fetchone()
        if prior:
            if not prior["id"] or (
                prior["finished"] is not None and prior["finished"] < _cutoff(store.settings)
            ):
                raise HTTPException(410, "This request's run has expired or was deleted.")
            if not store.settings.workflow_allowed(scope, prior["workflow_id"]):
                raise HTTPException(404, "Run unavailable.")
            if prior["digest"] != digest([person.user, prior["workflow_id"], request.prompt]):
                raise RunConflict("This request key belongs to another run.")
            state = _public(prior)
            revision = prior["deployment_revision"]
        else:
            head = db.execute(
                """SELECT * FROM studio_deployments WHERE workspace=? AND name=?
                   ORDER BY revision DESC LIMIT 1""",
                (scope, name),
            ).fetchone()
            if not head:
                raise HTTPException(404, "Deployment unavailable.")
            if (
                request.expected_revision is not None
                and request.expected_revision != head["revision"]
            ):
                raise RunConflict("Deployment changed. Review the current version before sending.")
            if head["paused"]:
                raise RunConflict("Deployment is paused.")
            entry = _resolve(blueprints, scope, head)
            revision = head["revision"]
            state = _admit(db, store, person, name, revision, entry, request.prompt, request_hash)
        return {**state, "deployment": name, "deployment_revision": revision}


def mount_deployments(
    app: Any,
    store: RunStore,
    blueprints: BlueprintStore,
    authorize: Callable,
    start: Callable,
    handled: Callable,
) -> None:
    with store.connect() as db:
        db.executescript(_SCHEMA)
    router = APIRouter(prefix="/studio/api/deployments")
    viewer = Depends(authorize("viewer"))
    operator = Depends(authorize("operator"))

    @router.get("")
    def index(person: Identity = viewer) -> dict:
        scope = person.workspace
        with store.connect() as db:
            db.execute("BEGIN")
            rows = db.execute(
                _REVISIONS
                + """ AND NOT EXISTS (
                    SELECT 1 FROM studio_deployments newer
                    WHERE newer.workspace=d.workspace AND newer.name=d.name
                    AND newer.revision>d.revision
                ) ORDER BY d.created DESC, d.name""",
                (scope, _cutoff(store.settings), scope),
            )
            return {
                "deployments": [_revision(row) for row in rows],
                "candidates": _candidates(db, blueprints, scope),
            }

    @router.get("/{name}")
    def detail(name: _Name, person: Identity = viewer) -> dict:
        scope = person.workspace
        cutoff = _cutoff(store.settings)
        with store.connect() as db:
            db.execute("BEGIN")
            rows = db.execute(
                _REVISIONS + " AND d.name=? ORDER BY d.revision DESC",
                (scope, cutoff, scope, name),
            )
            history = [_revision(row) for row in rows]
            if not history:
                raise HTTPException(404, "Deployment unavailable.")
            runs = db.execute(
                """SELECT w.id, w.status, d.revision, w.created, w.workflow_id
                   FROM studio_deployment_runs AS d JOIN workflow_runs AS w
                   ON w.id=d.run_id AND w.workspace=d.workspace
                   WHERE d.workspace=? AND d.name=? AND (w.finished IS NULL OR w.finished>=?)
                   ORDER BY w.created DESC LIMIT 20""",
                (scope, name, cutoff),
            )
            names = {item["revision"]: item["workflow_name"] for item in history}
            return {
                "deployment": history[0],
                "history": history,
                "runs": [
                    {
                        "id": r["id"],
                        "status": r["status"],
                        "revision": r["revision"],
                        "started": int(r["created"] * 1000),
                        "workflow_id": r["workflow_id"],
                        "workflow_name": names[r["revision"]],
                    }
                    for r in runs
                    if store.settings.workflow_allowed(scope, r["workflow_id"])
                ],
            }

    @router.post("/{name}", status_code=201)
    def change(name: _Name, request: DeploymentChange, person: Identity = operator) -> dict:
        with handled(), store.connect(write=True) as db:
            return _change(db, blueprints, person, name, request)

    @router.post("/{name}/runs", status_code=202)
    async def submit(name: _Name, request: DeploymentRun, person: Identity = operator) -> dict:
        with handled():
            state = await asyncio.to_thread(_submit, store, blueprints, person, name, request)
        start()
        return state

    app.include_router(router)

    from .launches import mount_launches

    mount_launches(app, store, blueprints, authorize, handled)

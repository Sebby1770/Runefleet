"""Bounded schedules. Each due slot and its deployment run commit together."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .blueprint_api import BlueprintStore
from .deployments import _admit, _resolve
from .runstore import RunConflict, RunStore, digest
from .studio import StudioRunRequest
from .workspace import Identity, StudioSettings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_schedules (
    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, name TEXT NOT NULL, prompt TEXT NOT NULL,
    endpoint TEXT NOT NULL, revision INTEGER NOT NULL,
    author TEXT NOT NULL, owner TEXT NOT NULL, shared INTEGER NOT NULL, created REAL NOT NULL,
    start_at REAL NOT NULL, interval_seconds INTEGER NOT NULL, max_runs INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'scheduled', version INTEGER NOT NULL DEFAULT 1,
    dispatched INTEGER NOT NULL DEFAULT 0, skipped INTEGER NOT NULL DEFAULT 0,
    next_at REAL, retry_at REAL NOT NULL DEFAULT 0, deferred TEXT,
    FOREIGN KEY (workspace, endpoint, revision) REFERENCES studio_deployments
);
CREATE INDEX IF NOT EXISTS schedules_due ON studio_schedules(next_at) WHERE state='scheduled';
CREATE INDEX IF NOT EXISTS schedules_latest ON studio_schedules(workspace, created DESC);
CREATE TABLE IF NOT EXISTS studio_schedule_runs (
    workspace TEXT NOT NULL, schedule_id TEXT NOT NULL REFERENCES studio_schedules,
    number INTEGER NOT NULL, revision INTEGER NOT NULL, run_id TEXT NOT NULL UNIQUE,
    scheduled_at REAL NOT NULL, dispatched_at REAL NOT NULL, skipped INTEGER NOT NULL,
    PRIMARY KEY (schedule_id, number)
);
CREATE TABLE IF NOT EXISTS studio_schedule_commands (
    workspace TEXT NOT NULL, request_hash TEXT NOT NULL, signature TEXT NOT NULL,
    schedule_id TEXT NOT NULL REFERENCES studio_schedules,
    PRIMARY KEY (workspace, request_hash)
);
"""

_LOOKUP = """
SELECT s.*, d.candidate, d.catalog_revision,
       (SELECT max(revision) FROM studio_deployments
        WHERE workspace=s.workspace AND name=s.endpoint) AS latest,
       (SELECT paused FROM studio_controls WHERE workspace=s.workspace) AS admission_paused
FROM studio_schedules s JOIN studio_deployments d
ON d.workspace=s.workspace AND d.name=s.endpoint AND d.revision=s.revision
WHERE s.workspace=?
"""

_Key = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^\S+$")]
_Revision = Annotated[int, Field(ge=1, le=2**31 - 1)]
_Id = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
_CLOSED = ("completed", "stopped")


class SchedulePlan(StudioRunRequest):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=1, max_length=80, pattern=r"^[^\r\n]+$")
    endpoint: str = Field(max_length=48, pattern=r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
    expected_revision: _Revision
    start_at: float | None = Field(default=None, allow_inf_nan=False)
    interval_seconds: int = Field(default=0, ge=0, le=30 * 86400)
    max_runs: int = Field(default=1, ge=1, le=100)

    @field_validator("name")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Enter a schedule name.")
        return value.strip()

    @model_validator(mode="after")
    def check_cadence(self) -> SchedulePlan:
        if self.interval_seconds == 0:
            if self.max_runs != 1:
                raise ValueError("A one-time schedule runs exactly once.")
        elif self.interval_seconds < 60 or self.max_runs < 2:
            raise ValueError("Choose at least 60 seconds between runs and at least two runs.")
        return self


class CreateSchedule(SchedulePlan):
    request_key: _Key


class ChangeSchedule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["pause", "resume", "stop", "rebind"]
    base_version: _Revision
    request_key: _Key
    expected_revision: _Revision | None = None

    @model_validator(mode="after")
    def check_rebind(self) -> ChangeSchedule:
        if (self.action == "rebind") != (self.expected_revision is not None):
            raise ValueError("Specify the endpoint revision only when rebinding.")
        return self


def _slot(due: float, interval: int, now: float) -> tuple[float, int]:
    """Coalesce a backlog into its most recent due slot, retaining the original cadence."""
    skipped = max(0, int((now - due) // interval)) if interval else 0
    return due + skipped * interval, skipped


def _preview(due: float | None, interval: int, remaining: int, now: float) -> list[float]:
    if due is None:
        return []
    slot, _ = _slot(due, interval, now)
    return [slot + i * interval for i in range(min(remaining, 5))]


def _operators(settings: StudioSettings) -> set[tuple[str, str]]:
    # Never persist a bearer credential to replay on a person's behalf.
    if not settings.shared:
        return {("local", "local")}
    identities = settings._file_keys() if settings.identity_file else settings.identities
    return {(p.workspace, p.user) for p in (identities or {}).values() if p.can("operator")}


def _blocked(
    row: sqlite3.Row, settings: StudioSettings, operators: set[tuple[str, str]]
) -> str | None:
    if settings.identity_resolver is not None:
        return "This identity provider cannot authorize unattended runs."
    if row["revision"] != row["latest"]:
        return "Endpoint revision changed. Review the current revision and rebind."
    if row["shared"] != settings.shared or (row["workspace"], row["owner"]) not in operators:
        return "The owner no longer has operator access. Rebind with an authorized account."
    if row["admission_paused"]:
        return "The workspace has paused new runs."
    if settings.redact(row["prompt"]) != row["prompt"]:
        return "The prompt contains a restricted value. Stop and replace this schedule."
    return None


def _entry(
    row: sqlite3.Row, settings: StudioSettings, operators: set[tuple[str, str]]
) -> dict[str, Any]:
    flow = json.loads(row["candidate"])
    reason = _blocked(row, settings, operators) or row["deferred"]
    status = row["state"]
    if status == "scheduled" and reason:
        status = "blocked"
    return {
        **{
            k: row[k]
            for k in (
                "id",
                "endpoint",
                "revision",
                "version",
                "owner",
                "author",
                "created",
                "start_at",
                "interval_seconds",
                "max_runs",
                "dispatched",
                "skipped",
                "next_at",
            )
        },
        "name": settings.redact(row["name"]),
        **{
            k: flow[k]
            for k in ("workflow_id", "workflow_name", "workflow_version", "requires_agents")
        },
        "status": status,
        "reason": reason if status not in _CLOSED else None,
        "requires_rebind": status not in _CLOSED
        and (
            row["revision"] != row["latest"]
            or row["shared"] != settings.shared
            or (row["workspace"], row["owner"]) not in operators
        ),
    }


def _find(db: sqlite3.Connection, settings: StudioSettings, scope: str, key: str) -> sqlite3.Row:
    row = db.execute(_LOOKUP + " AND s.id=?", (scope, key)).fetchone()
    if not row or not settings.workflow_allowed(scope, json.loads(row["candidate"])["workflow_id"]):
        raise HTTPException(404, "Schedule unavailable.")
    return row


def _detail(
    db: sqlite3.Connection, settings: StudioSettings, scope: str, key: str
) -> dict[str, Any]:
    item = _find(db, settings, scope, key)
    now = time.time()
    runs = db.execute(
        """SELECT r.number, r.revision, r.scheduled_at, r.dispatched_at, r.skipped,
                  w.id AS run_id, COALESCE(w.status,'expired') AS status
           FROM studio_schedule_runs r LEFT JOIN workflow_runs w
           ON w.workspace=r.workspace AND w.id=r.run_id AND (w.finished IS NULL OR w.finished>=?)
           WHERE r.workspace=? AND r.schedule_id=? ORDER BY number DESC""",
        (now - settings.retention_days * 86400, scope, key),
    )
    return {
        **_entry(item, settings, _operators(settings)),
        "enabled": settings.identity_resolver is None,
        "prompt": settings.redact(item["prompt"]),
        "preview": _preview(
            item["next_at"], item["interval_seconds"], item["max_runs"] - item["dispatched"], now
        ),
        "occurrences": [dict(r) for r in runs],
    }


class ScheduleStore:
    def __init__(self, store: RunStore, blueprints: BlueprintStore):
        self.store = store
        self.settings = store.settings
        self.blueprints = blueprints
        with store.connect() as db:
            db.executescript(_SCHEMA)

    def _target(
        self, db: sqlite3.Connection, person: Identity, endpoint: str, revision: int
    ) -> sqlite3.Row:
        if self.settings.identity_resolver is not None:
            raise HTTPException(403, "Request-only identities cannot authorize unattended runs.")
        head = db.execute(
            """SELECT * FROM studio_deployments WHERE workspace=? AND name=?
               ORDER BY revision DESC LIMIT 1""",
            (person.workspace, endpoint),
        ).fetchone()
        if not head:
            raise HTTPException(404, "Deployment unavailable.")
        if revision != head["revision"]:
            raise RunConflict("The endpoint changed. Review its latest revision.")
        if head["paused"]:
            raise RunConflict("Resume this endpoint before scheduling it.")
        _resolve(self.blueprints, person.workspace, head)
        return head

    def plan(self, db: sqlite3.Connection, person: Identity, plan: SchedulePlan) -> dict[str, Any]:
        now = time.time()
        start = now if plan.start_at is None else plan.start_at
        if not now - 60 <= start <= now + 365 * 86400:
            raise HTTPException(422, "Choose a start within the next year or start now.")
        if any(self.settings.redact(v) != v for v in (plan.name, plan.prompt)):
            raise HTTPException(422, "Remove sensitive values from the schedule.")
        head = self._target(db, person, plan.endpoint, plan.expected_revision)
        target = json.loads(head["candidate"])
        return {
            "server_time": now,
            "preview": _preview(start, plan.interval_seconds, plan.max_runs, now),
            **{k: target[k] for k in ("workflow_name", "workflow_version", "requires_agents")},
        }

    def _create(self, db: sqlite3.Connection, person: Identity, request: CreateSchedule) -> str:
        plan = self.plan(db, person, request)
        count = db.execute(
            "SELECT count(*) FROM studio_schedules WHERE workspace=? AND next_at IS NOT NULL",
            (person.workspace,),
        ).fetchone()[0]
        if count >= 100:
            raise HTTPException(409, "Stop an existing schedule before adding more than 100.")
        key = uuid4().hex
        start = request.start_at if request.start_at is not None else plan["server_time"]
        db.execute(
            """INSERT INTO studio_schedules
               (id,workspace,name,prompt,endpoint,revision,author,owner,shared,
                created,start_at,next_at,interval_seconds,max_runs)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                key,
                person.workspace,
                request.name,
                request.prompt,
                request.endpoint,
                request.expected_revision,
                person.user,
                person.user,
                self.settings.shared,
                plan["server_time"],
                start,
                start,
                request.interval_seconds,
                request.max_runs,
            ),
        )
        return key

    def _change(
        self, db: sqlite3.Connection, person: Identity, key: str, request: ChangeSchedule
    ) -> None:
        row = _find(db, self.settings, person.workspace, key)
        if row["version"] != request.base_version:
            raise RunConflict("The schedule changed. Refresh before making a new change.")
        state = row["state"]
        if state in _CLOSED:
            raise RunConflict("A finished or stopped schedule cannot be changed.")
        revision = row["revision"]
        owner = row["owner"]
        shared = row["shared"]
        if request.action == "rebind":
            assert request.expected_revision is not None
            self._target(db, person, row["endpoint"], request.expected_revision)
            revision, owner, shared = request.expected_revision, person.user, self.settings.shared
        elif request.action == "pause" and state == "scheduled":
            state = "paused"
        elif request.action == "resume" and state == "paused":
            reason = _blocked(row, self.settings, _operators(self.settings))
            if reason:
                raise RunConflict(reason)
            self._target(db, person, row["endpoint"], revision)
            state = "scheduled"
        elif request.action == "stop":
            state = "stopped"
        else:
            raise RunConflict("The schedule is already in that state.")
        db.execute(
            """UPDATE studio_schedules SET version=version+1, state=?, revision=?, owner=?, shared=?,
                   retry_at=0, deferred=NULL, next_at=CASE WHEN ?='stopped' THEN NULL ELSE next_at END
               WHERE id=?""",
            (state, revision, owner, shared, state, key),
        )

    def apply(
        self, person: Identity, request: CreateSchedule | ChangeSchedule, key: str | None = None
    ) -> dict:
        scope = person.workspace
        hashed = digest(request.request_key)
        signature = digest([person.user, key, request.model_dump()])
        with self.store.connect(write=True) as db:
            prior = db.execute(
                "SELECT * FROM studio_schedule_commands WHERE workspace=? AND request_hash=?",
                (scope, hashed),
            ).fetchone()
            if prior:
                if prior["signature"] != signature:
                    raise RunConflict("This key belongs to another schedule request.")
                return _detail(db, self.settings, scope, prior["schedule_id"])
            if isinstance(request, CreateSchedule):
                key = self._create(db, person, request)
                action = "created"
            else:
                assert key is not None
                self._change(db, person, key, request)
                action = request.action
            db.execute(
                """INSERT INTO studio_schedule_commands
                   (workspace,request_hash,signature,schedule_id) VALUES (?,?,?,?)""",
                (scope, hashed, signature, key),
            )
            self.settings.audit(db, person, "schedule." + action, key)
            return _detail(db, self.settings, scope, key)

    def tick(self) -> None:
        """Admit a bounded group of due slots. Each has its own short write transaction."""
        now = time.time()
        with self.store.connect() as db:
            due = db.execute(
                """SELECT workspace,id FROM studio_schedules
                   WHERE state='scheduled' AND next_at<=? AND retry_at<=?
                   ORDER BY max(next_at,retry_at),id LIMIT 16""",
                (now, now),
            ).fetchall()
        for scope, key in due:
            self._dispatch(scope, key)

    @staticmethod
    def _defer(db: sqlite3.Connection, key: str, now: float, reason: str) -> None:
        # Order retries behind newly due work so blocked schedules cannot starve the queue.
        db.execute(
            "UPDATE studio_schedules SET retry_at=?, deferred=? WHERE id=?",
            (now + 3, reason, key),
        )

    def _dispatch(self, scope: str, key: str) -> None:
        with self.store.connect(write=True) as db:
            now = time.time()
            row = db.execute(_LOOKUP + " AND s.id=?", (scope, key)).fetchone()
            if (
                not row
                or row["state"] != "scheduled"
                or row["next_at"] > now
                or row["retry_at"] > now
            ):
                return
            try:
                reason = _blocked(row, self.settings, _operators(self.settings))
            except ValueError:
                reason = "Identity service unavailable."
            if not reason:
                active = db.execute(
                    """SELECT 1 FROM studio_schedule_runs r JOIN workflow_runs w ON w.id=r.run_id
                       WHERE r.schedule_id=? AND r.number=? AND w.status IN ('queued','running')""",
                    (key, row["dispatched"]),
                ).fetchone()
                if active:
                    reason = "Waiting for the previous run to finish."
            if reason:
                self._defer(db, key, now, reason)
                return
            try:
                entry = _resolve(self.blueprints, scope, row)
            except (RunConflict, HTTPException, KeyError, ValueError):
                self._defer(
                    db,
                    key,
                    now,
                    "The pinned workflow is unavailable. Check its agents and revision.",
                )
                return

            interval = row["interval_seconds"]
            due, missed = _slot(row["next_at"], interval, now)
            number = row["dispatched"] + 1
            person = Identity(workspace=scope, user=row["owner"], role="operator")
            try:
                run = _admit(
                    db,
                    self.store,
                    person,
                    row["endpoint"],
                    row["revision"],
                    entry,
                    row["prompt"],
                    digest(f"schedule {key} {number}"),
                )
            except (OverflowError, PermissionError) as exc:
                self._defer(db, key, now, str(exc))
                return

            db.execute(
                """INSERT INTO studio_schedule_runs
                   (workspace,schedule_id,number,revision,run_id,scheduled_at,dispatched_at,skipped)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (scope, key, number, row["revision"], run["id"], due, now, missed),
            )
            finished = number == row["max_runs"]
            db.execute(
                """UPDATE studio_schedules
                   SET state=?, dispatched=?, skipped=skipped+?, next_at=?, retry_at=0, deferred=NULL
                   WHERE id=?""",
                (
                    "completed" if finished else "scheduled",
                    number,
                    missed,
                    None if finished else due + interval,
                    key,
                ),
            )
            self.settings.audit(db, person, "schedule.dispatched", f"{key}/{number}/{run['id']}")


def schedule_index(
    db: sqlite3.Connection, settings: StudioSettings, scope: str, now: float
) -> dict[str, Any]:
    """Read the authorized schedules inside the caller's transaction."""
    rows = db.execute(
        _LOOKUP
        + """
          ORDER BY (s.next_at IS NULL),s.created DESC LIMIT (
            SELECT 30+count(*) FROM studio_schedules WHERE workspace=? AND next_at IS NOT NULL
          )""",
        (scope, scope),
    )
    operators = _operators(settings)
    return {
        "enabled": settings.identity_resolver is None,
        "server_time": now,
        "schedules": [
            _entry(row, settings, operators)
            for row in rows
            if settings.workflow_allowed(scope, json.loads(row["candidate"])["workflow_id"])
        ],
    }


def mount_schedules(
    app: Any, store: RunStore, blueprints: BlueprintStore, authorize: Callable, handled: Callable
) -> ScheduleStore:
    schedules = ScheduleStore(store, blueprints)
    settings = store.settings
    router = APIRouter(prefix="/studio/api/schedules")
    viewer = Depends(authorize("viewer"))
    operator = Depends(authorize("operator"))

    @router.post("/preview")
    def preview(request: SchedulePlan, person: Identity = operator) -> dict:
        with handled(), store.connect() as db:
            return schedules.plan(db, person, request)

    @router.get("")
    def index(person: Identity = viewer) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            return schedule_index(db, settings, person.workspace, time.time())

    @router.get("/{schedule_id}")
    def detail(schedule_id: _Id, person: Identity = viewer) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            return _detail(db, settings, person.workspace, schedule_id)

    @router.post("", status_code=201)
    def create(request: CreateSchedule, person: Identity = operator) -> dict:
        with handled():
            return schedules.apply(person, request)

    @router.post("/{schedule_id}")
    def change(schedule_id: _Id, request: ChangeSchedule, person: Identity = operator) -> dict:
        with handled():
            return schedules.apply(person, request, schedule_id)

    app.include_router(router)
    return schedules

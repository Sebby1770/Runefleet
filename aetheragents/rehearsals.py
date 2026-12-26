"""Replay selected endpoint inputs on a candidate while preserving recorded evidence."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable
from decimal import Decimal
from itertools import islice
from typing import TYPE_CHECKING, Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import health
from .blueprint_api import BlueprintStore
from .blueprints import Blueprint
from .deployments import _Key, _Name
from .runstore import RunConflict, RunStore, digest
from .workspace import Identity, StudioSettings

if TYPE_CHECKING:
    from .durable import RunWorker

_SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_rehearsals (
    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, name TEXT, author TEXT, created REAL NOT NULL,
    endpoint TEXT NOT NULL, revision INTEGER NOT NULL, policy_version INTEGER NOT NULL,
    workflow_id TEXT NOT NULL, candidate_id TEXT NOT NULL, total INTEGER NOT NULL,
    request_hash TEXT NOT NULL, signature TEXT NOT NULL, UNIQUE(workspace,request_hash)
);
CREATE INDEX IF NOT EXISTS rehearsal_latest ON studio_rehearsals(workspace,created DESC);
CREATE INDEX IF NOT EXISTS rehearsal_candidate ON studio_rehearsals(workspace,endpoint,candidate_id,created DESC);
CREATE TABLE IF NOT EXISTS studio_rehearsal_runs (
    rehearsal_id TEXT NOT NULL REFERENCES studio_rehearsals(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, side TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
    PRIMARY KEY(rehearsal_id,position,side)
);
CREATE INDEX IF NOT EXISTS rehearsal_retention ON studio_rehearsal_runs(run_id);
CREATE TRIGGER IF NOT EXISTS rehearsal_expiry AFTER DELETE ON studio_rehearsal_runs
WHEN NOT EXISTS (SELECT 1 FROM studio_rehearsal_runs WHERE rehearsal_id=OLD.rehearsal_id)
BEGIN
    UPDATE studio_rehearsals SET name=NULL,author=NULL WHERE id=OLD.rehearsal_id;
END;
"""

# Keep references to the exact policy and workflow versions. A newer policy can
# mark an old rehearsal stale, but must never silently change its verdict.
_VISIBLE = """
SELECT j.*, b.blueprint_id, b.version AS workflow_version, b.definition,
       c.version AS candidate_version, p.rules, p.author AS policy_author, p.created AS policy_created,
       (EXISTS (SELECT 1 FROM studio_deployments d WHERE d.workspace=j.workspace
            AND d.name=j.endpoint AND d.revision>j.revision)
        OR EXISTS (SELECT 1 FROM studio_health_policies newer WHERE newer.workspace=j.workspace
            AND newer.name=j.endpoint AND newer.version>j.policy_version)) AS stale
FROM studio_rehearsals j
JOIN studio_blueprints b ON b.workspace=j.workspace AND b.workflow_id=j.workflow_id
JOIN studio_blueprints c ON c.workspace=j.workspace AND c.workflow_id=j.candidate_id
LEFT JOIN studio_health_policies p ON p.workspace=j.workspace AND p.name=j.endpoint
    AND p.version=j.policy_version
WHERE j.workspace=:scope AND j.name IS NOT NULL AND allowed(j.workflow_id) AND allowed(j.candidate_id)
    AND EXISTS (SELECT 1 FROM studio_rehearsal_runs t JOIN workflow_runs w ON t.run_id=w.id
        WHERE t.rehearsal_id=j.id AND w.workspace=j.workspace AND (w.finished IS NULL OR w.finished>=:since))
    AND NOT EXISTS (SELECT 1 FROM studio_rehearsal_runs t JOIN workflow_runs w ON t.run_id=w.id
        WHERE t.rehearsal_id=j.id AND NOT allowed(w.workflow_id))
"""

# Keep positions even when just one run disappears. Each pair consists of one
# original deployment request and one new, un-routed run.
_EVIDENCE = """
SELECT t.position, t.side, w.id, w.status, w.created, w.finished, w.workflow_id, d.revision,
       b.definition, b.version AS workflow_version,
       CASE WHEN length(CAST(w.snapshot AS BLOB)) <= :max_size THEN w.snapshot END AS snapshot,
       NULL AS state, NULL AS schedule_id, NULL AS schedule_number
FROM studio_rehearsal_runs t
JOIN workflow_runs w ON w.workspace=:scope AND w.id=t.run_id
JOIN studio_blueprints b ON b.workspace=w.workspace AND b.workflow_id=w.workflow_id
LEFT JOIN studio_deployment_runs d ON d.workspace=w.workspace AND d.run_id=w.id
WHERE t.rehearsal_id=:id AND (w.finished IS NULL OR w.finished>=:since)
ORDER BY t.position,t.side
"""

_Id = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
_ENDPOINT = r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$"
_WORKFLOW = r"^bp-[a-f0-9]{32}-v[1-9][0-9]{0,9}$"
_MAX_RUNS = 10
_OUTPUT_LIMIT = 2000


class CreateRehearsal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=1, max_length=80, pattern=r"^[^\r\n]+$")
    endpoint: str = Field(max_length=48, pattern=_ENDPOINT)
    expected_revision: int = Field(ge=1, le=2**31 - 1)
    policy_version: int = Field(ge=0, le=2**31 - 1)
    candidate_id: str = Field(pattern=_WORKFLOW)
    run_ids: list[_Id] = Field(min_length=1, max_length=_MAX_RUNS)
    request_key: _Key

    @model_validator(mode="after")
    def validate_selection(self) -> CreateRehearsal:
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("Name the rehearsal.")
        if len(self.run_ids) != len(set(self.run_ids)):
            raise ValueError("Select each request at most once.")
        return self


def _context(db: sqlite3.Connection, settings: StudioSettings, scope: str) -> dict:
    db.create_function("allowed", 1, lambda wid: settings.workflow_allowed(scope, wid))
    now = time.time()
    return {
        "scope": scope,
        "now": now,
        "since": now - settings.retention_days * 86400,
        "max_size": health._SNAPSHOT_LIMIT,
    }


def _public_policy(policy: dict, settings: StudioSettings) -> dict:
    return {
        **policy,
        **{k: settings.redact(policy[k]) for k in ("required_text", "forbidden_text")},
        "author": settings.redact(policy["author"]) if policy["author"] is not None else None,
    }


def _input(row: sqlite3.Row, settings: StudioSettings) -> tuple[str, str | None]:
    if row["status"] not in ("completed", "failed"):
        return "", "Choose a completed or failed request."
    if row["snapshot"] is None:
        return "", "Result too large to verify."
    prompt = json.loads(row["snapshot"])["prompt"]
    if not prompt.strip() or len(prompt) > 4000:
        return "", "Input unavailable."
    if "[redacted]" in prompt.casefold() or prompt != settings.redact(prompt):
        return "", "Redacted inputs cannot be replayed."
    return prompt, None


def _versions(
    db: sqlite3.Connection, blueprints: BlueprintStore, scope: str, key: str
) -> list[dict]:
    rows = db.execute(
        """SELECT workflow_id,version,definition FROM studio_blueprints
           WHERE workspace=? AND blueprint_id=? ORDER BY version DESC""",
        (scope, key),
    )
    versions = []
    for row in rows:
        if not blueprints.settings.workflow_allowed(scope, row["workflow_id"]):
            continue
        flow = Blueprint.model_validate_json(row["definition"])
        try:
            blueprints.profiles(scope).require(flow)
            available = True
        except ValueError:
            available = False
        versions.append(
            {
                "id": row["workflow_id"],
                "version": row["version"],
                "name": blueprints.settings.redact(flow.name),
                "available": available,
                "uses_profiles": any(n.operation == "agent" for n in flow.nodes),
            }
        )
    return versions


def _source(
    db: sqlite3.Connection, blueprints: BlueprintStore, ctx: dict, endpoint: str, limit: int
) -> dict:
    settings, scope = blueprints.settings, ctx["scope"]
    head = health._head(db, settings, scope, endpoint)
    live = json.loads(head["candidate"])
    policy = health._policies(db, scope, endpoint)[0]
    sample = health._sample(db, settings, head, policy["version"], ctx["now"])
    runs = []
    for row in islice(sample, health._REQUESTS):
        prompt, blocked = _input(row, settings)
        runs.append(
            {
                **health._request(row, policy, ctx["now"]),
                "prompt": prompt,
                "selectable": blocked is None,
                "blocked_reason": blocked,
            }
        )
    return {
        "endpoint": endpoint,
        "revision": head["revision"],
        "paused": bool(head["paused"]),
        **{k: live[k] for k in ("workflow_id", "workflow_version", "blueprint_id")},
        "workflow_name": settings.redact(live["workflow_name"]),
        "policy": _public_policy(policy, settings),
        "versions": _versions(db, blueprints, scope, live["blueprint_id"]),
        "runs": runs,
        "partial": next(sample, None) is not None,
        "limit": limit,
    }


def _admit(
    db: sqlite3.Connection,
    store: RunStore,
    blueprints: BlueprintStore,
    person: Identity,
    request: CreateRehearsal,
    limit: int,
    ctx: dict,
) -> str:
    settings, scope = store.settings, person.workspace
    key = digest(request.request_key)
    signature = digest([person.user, request.model_dump()])
    prior = db.execute(
        "SELECT id,signature FROM studio_rehearsals WHERE workspace=? AND request_hash=?",
        (scope, key),
    ).fetchone()
    if prior:
        if prior["signature"] != signature:
            raise RunConflict("This rehearsal key belongs to different inputs.")
        return prior["id"]

    if len(request.run_ids) > limit:
        raise HTTPException(422, f"Select at most {limit} requests.")
    if settings.redact(request.name) != request.name:
        raise HTTPException(422, "Remove sensitive values from the rehearsal name.")

    head = health._head(db, settings, scope, request.endpoint)
    live = json.loads(head["candidate"])
    policy = health._policies(db, scope, request.endpoint)[0]
    if (head["revision"], policy["version"]) != (request.expected_revision, request.policy_version):
        raise RunConflict(
            "Endpoint or checks changed. Review the current requests before retrying."
        )
    if not settings.workflow_allowed(scope, request.candidate_id):
        raise KeyError(request.candidate_id)
    entry, _ = blueprints.resolve(scope, request.candidate_id)
    if entry["blueprint_id"] != live["blueprint_id"] or entry["id"] == live["workflow_id"]:
        raise HTTPException(422, "Choose another saved version of this endpoint's workflow.")

    # Read prompts from the deployment journal. Never trust submitted task text,
    # or accept arbitrary Builder, batch, experiment or other endpoint IDs.
    sample = health._sample(db, settings, head, policy["version"], ctx["now"])
    selected = {
        row["id"]: _input(row, settings)
        for row in islice(sample, health._REQUESTS)
        if row["id"] in request.run_ids
    }
    if len(selected) != len(request.run_ids):
        raise RunConflict("A selected request is no longer available. Refresh the sample.")
    for _, blocked in selected.values():
        if blocked:
            raise RunConflict(blocked)

    job = uuid4().hex
    db.execute(
        """INSERT INTO studio_rehearsals
           (id,workspace,name,author,created,endpoint,revision,policy_version,workflow_id,
            candidate_id,total,request_hash,signature)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            job,
            scope,
            request.name,
            person.user,
            ctx["now"],
            request.endpoint,
            head["revision"],
            policy["version"],
            live["workflow_id"],
            entry["id"],
            len(request.run_ids),
            key,
            signature,
        ),
    )
    for position, run_id in enumerate(request.run_ids):
        state = store.create_in(
            db, person, entry, selected[run_id][0], f"rehearsal {job} {position}"
        )
        db.executemany(
            """INSERT INTO studio_rehearsal_runs(rehearsal_id,position,side,run_id)
               VALUES(?,?,?,?)""",
            [(job, position, "baseline", run_id), (job, position, "candidate", state["id"])],
        )
    settings.audit(db, person, "rehearsal.created", job)
    return job


def _expired() -> dict:
    return {
        "id": None,
        "workflow_id": None,
        "workflow_version": None,
        "revision": None,
        "started": None,
        "finished": None,
        "status": "expired",
        "duration_ms": None,
        "cost_usd": None,
        "verdict": "expired",
        "reasons": ["Evidence unavailable"],
        "outputs": {},
        "truncated": False,
    }


def _observation(
    row: sqlite3.Row, settings: StudioSettings, policy: dict, now: float, detail: bool
) -> tuple[dict, str | None]:
    observed = health._request(row, policy, now)
    for k in ("triage", "schedule_id", "schedule_number"):
        del observed[k]
    observed.update(outputs={}, truncated=False)
    if row["status"] != "completed" or row["snapshot"] is None:
        return observed, None
    nodes = json.loads(row["snapshot"])["nodes"]
    definition = json.loads(row["definition"])["nodes"]
    inputs = {key for n in definition for key in n["depends_on"]}
    outputs = {
        n["id"]: nodes.get(n["id"], {}).get("output") or ""
        for n in definition
        if n["id"] not in inputs
    }
    # Exact comparison uses the full saved outputs, before display truncation.
    if detail:
        for node_id, value in outputs.items():
            text = settings.redact(value)
            observed["outputs"][settings.redact(node_id)] = text[:_OUTPUT_LIMIT]
            observed["truncated"] |= len(text) > _OUTPUT_LIMIT
    return observed, digest(outputs)


def _change(before: str, after: str) -> str:
    if after == "active":
        return "pending"
    if before == "expired" or after in ("cancelled", "expired"):
        return "incomplete"
    if before == after:
        return "unchanged"
    return "improvement" if after == "pass" else "regression"


def _stats(rows: list[dict]) -> dict:
    stats = health._stats(rows)
    costs = [r["cost_usd"] for r in rows if r["verdict"] in ("pass", "breach")]
    return {
        **stats,
        "expired": sum(r["verdict"] == "expired" for r in rows),
        "cost_usd": float(sum(Decimal(str(c)) for c in costs))
        if costs and None not in costs
        else None,
    }


def _evaluate(
    db: sqlite3.Connection,
    settings: StudioSettings,
    ctx: dict,
    job: sqlite3.Row,
    *,
    detail: bool,
) -> dict:
    policy = health._DEFAULT
    if job["policy_version"]:
        policy = {
            "version": job["policy_version"],
            "created": job["policy_created"],
            "author": job["policy_author"],
            **json.loads(job["rules"]),
        }
    pairs: list[dict] = [
        {"prompt": None, "baseline": _expired(), "candidate": _expired(), "output_changed": None}
        for _ in range(job["total"])
    ]
    for row in db.execute(_EVIDENCE, {**ctx, "id": job["id"]}):
        pair = pairs[row["position"]]
        observed, fingerprint = _observation(row, settings, policy, ctx["now"], detail)
        pair[row["side"]] = observed
        if row["side"] == "baseline":
            if detail and row["snapshot"] is not None:
                pair["prompt"] = settings.redact(json.loads(row["snapshot"])["prompt"])
            pair["fingerprint"] = fingerprint
        elif fingerprint is not None and pair.get("fingerprint") is not None:
            pair["output_changed"] = fingerprint != pair["fingerprint"]

    for pair in pairs:
        pair.pop("fingerprint", None)
        pair["change"] = _change(pair["baseline"]["verdict"], pair["candidate"]["verdict"])
    baseline = _stats([p["baseline"] for p in pairs])
    candidate = _stats([p["candidate"] for p in pairs])
    changes = Counter(p["change"] for p in pairs)
    if candidate["active"]:
        status = "queued" if all(p["candidate"]["status"] == "queued" for p in pairs) else "running"
        verdict = "pending"
    else:
        status = (
            "expired"
            if baseline["expired"] or candidate["expired"]
            else "cancelled"
            if candidate["cancelled"]
            else "completed"
        )
        verdict = "pass" if status == "completed" and candidate["passed"] == len(pairs) else "hold"
    return {
        "status": status,
        "verdict": verdict,
        "finished": len(pairs) - candidate["active"],
        "regressions": changes["regression"],
        "improvements": changes["improvement"],
        "unchanged_breaches": sum(
            p["change"] == "unchanged" and p["candidate"]["verdict"] == "breach" for p in pairs
        ),
        "changed_outputs": sum(p["output_changed"] is True for p in pairs),
        "baseline": baseline,
        "candidate": candidate,
        **({"policy": _public_policy(policy, settings), "pairs": pairs} if detail else {}),
    }


class _Recent:
    """Avoid re-reading hundreds of run snapshots on each search or overview refresh.

    Only cache terminal aggregate counts and measurements. Visibility, redaction,
    endpoint state and retention are checked on every read in its own snapshot.
    """

    def __init__(self) -> None:
        self._stats: dict[tuple[str, str], dict] = {}
        self._lock = threading.Lock()

    def read(
        self, db: sqlite3.Connection, settings: StudioSettings, ctx: dict, job: sqlite3.Row
    ) -> dict:
        key = (ctx["scope"], job["id"])
        with self._lock:
            cached = self._stats.get(key)
        if cached is not None:
            count = db.execute(
                """SELECT COUNT(*) FROM studio_rehearsal_runs t JOIN workflow_runs w ON t.run_id=w.id
                   WHERE t.rehearsal_id=? AND w.workspace=? AND w.finished>=?""",
                (job["id"], ctx["scope"], ctx["since"]),
            ).fetchone()[0]
            if count == 2 * job["total"]:
                return cached
        result = _evaluate(db, settings, ctx, job, detail=False)
        if result["status"] in ("completed", "cancelled"):
            with self._lock:
                if len(self._stats) >= 120:
                    self._stats.pop(next(iter(self._stats)))
                self._stats[key] = result
        return result


def _render(
    db: sqlite3.Connection,
    settings: StudioSettings,
    ctx: dict,
    job: sqlite3.Row,
    recent: _Recent | None = None,
) -> dict:
    return {
        **{
            k: job[k]
            for k in (
                "id",
                "created",
                "endpoint",
                "revision",
                "policy_version",
                "workflow_id",
                "workflow_version",
                "blueprint_id",
                "candidate_id",
                "candidate_version",
                "total",
            )
        },
        "name": settings.redact(job["name"]),
        "author": settings.redact(job["author"]),
        "workflow_name": settings.redact(json.loads(job["definition"])["name"]),
        "stale": bool(job["stale"]),
        **(
            recent.read(db, settings, ctx, job)
            if recent is not None
            else _evaluate(db, settings, ctx, job, detail=True)
        ),
    }


def _lookup(db: sqlite3.Connection, ctx: dict, key: str) -> sqlite3.Row:
    row = db.execute(_VISIBLE + " AND j.id=:id", {**ctx, "id": key}).fetchone()
    if row is None:
        raise HTTPException(404, "Rehearsal unavailable.")
    return row


def mount_rehearsals(
    app: Any, authorize: Callable, worker: RunWorker, blueprints: BlueprintStore, handled: Callable
) -> None:
    store = worker.store
    settings = store.settings
    with store.connect() as db:
        db.executescript(_SCHEMA)
    router = APIRouter(prefix="/studio/api/rehearsals")
    viewer = Depends(authorize("viewer"))
    operator = Depends(authorize("operator"))
    limit = min(_MAX_RUNS, settings.max_active * 8)
    summaries = _Recent()

    @router.get("/source/{endpoint}")
    def source(endpoint: _Name, person: Identity = viewer) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            return _source(
                db, blueprints, _context(db, settings, person.workspace), endpoint, limit
            )

    def enqueue(person: Identity, request: CreateRehearsal) -> dict:
        with store.connect(write=True) as db:
            ctx = _context(db, settings, person.workspace)
            key = _admit(db, store, blueprints, person, request, limit, ctx)
            return _render(db, settings, ctx, _lookup(db, ctx, key))

    @router.post("", status_code=202)
    async def submit(request: CreateRehearsal, person: Identity = operator) -> dict:
        with handled():
            result = await asyncio.to_thread(enqueue, person, request)
        worker.start()
        return result

    @router.get("")
    def index(
        limit: Annotated[int, Query(ge=1, le=30)] = 30,
        endpoint: Annotated[str | None, Query(max_length=48, pattern=_ENDPOINT)] = None,
        candidate_id: Annotated[str | None, Query(pattern=_WORKFLOW)] = None,
        person: Identity = viewer,
    ) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            ctx = _context(db, settings, person.workspace)
            query = _VISIBLE
            if endpoint is not None:
                query += " AND j.endpoint=:endpoint"
            if candidate_id is not None:
                query += " AND j.candidate_id=:candidate"
            recent = db.execute(
                query + " ORDER BY j.created DESC,j.rowid DESC LIMIT :size",
                {**ctx, "endpoint": endpoint, "candidate": candidate_id, "size": limit + 1},
            )
            entries = [_render(db, settings, ctx, job, summaries) for job in islice(recent, limit)]
            return {"rehearsals": entries, "partial": next(recent, None) is not None}

    @router.get("/{rehearsal_id}")
    def detail(rehearsal_id: str, person: Identity = viewer) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            ctx = _context(db, settings, person.workspace)
            return _render(db, settings, ctx, _lookup(db, ctx, rehearsal_id))

    @router.get("/{rehearsal_id}/brief")
    def brief(rehearsal_id: str, person: Identity = viewer) -> dict[str, str]:
        from runefleet.client import Rehearsal
        from runefleet.rehearsal import render_brief

        return {"html": render_brief(Rehearsal.model_validate(detail(rehearsal_id, person)))}

    @router.post("/{rehearsal_id}/cancel")
    def cancel(rehearsal_id: str, person: Identity = operator) -> dict:
        with store.connect(write=True) as db:
            ctx = _context(db, settings, person.workspace)
            job = _lookup(db, ctx, rehearsal_id)
            active = db.execute(
                """SELECT w.id FROM studio_rehearsal_runs t JOIN workflow_runs w ON w.id=t.run_id
                   WHERE t.rehearsal_id=? AND t.side='candidate' AND w.workspace=?
                   AND w.status IN ('queued','running')""",
                (rehearsal_id, person.workspace),
            ).fetchall()
            for run in active:
                store.cancel_in(db, person, run["id"])
            if active:
                settings.audit(db, person, "rehearsal.cancelled", rehearsal_id)
            return _render(db, settings, ctx, job)

    app.include_router(router)

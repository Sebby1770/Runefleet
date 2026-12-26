"""Assess recent deployment requests in one snapshot, without rerunning a workflow."""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .deployments import _Name
from .runstore import digest
from .schedules import schedule_index
from .workspace import Identity, StudioSettings

_ENDPOINTS = 50
_REQUESTS = 100
_HISTORY = 50
_SNAPSHOT_LIMIT = 512 * 1024

_SCHEMA = """
CREATE INDEX IF NOT EXISTS monitored_requests ON studio_deployment_runs(workspace, name);
CREATE TABLE IF NOT EXISTS studio_health_policies (
    workspace TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
    author TEXT NOT NULL, created REAL NOT NULL, rules TEXT NOT NULL,
    PRIMARY KEY(workspace, name, version)
);
CREATE TABLE IF NOT EXISTS studio_health_events (
    id INTEGER PRIMARY KEY, workspace TEXT NOT NULL, name TEXT NOT NULL,
    author TEXT NOT NULL, created REAL NOT NULL, policy_version INTEGER NOT NULL,
    action TEXT NOT NULL, note TEXT NOT NULL, count INTEGER NOT NULL, latest_run_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS health_history ON studio_health_events(workspace, name, id DESC);
CREATE INDEX IF NOT EXISTS health_expiry ON studio_health_events(latest_run_id);
CREATE TABLE IF NOT EXISTS studio_health_decisions (
    run_id TEXT PRIMARY KEY, policy_version INTEGER NOT NULL, state TEXT NOT NULL,
    author TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS health_expiry_cleanup AFTER DELETE ON workflow_runs
BEGIN
    DELETE FROM studio_health_decisions WHERE run_id=OLD.id;
    DELETE FROM studio_health_events WHERE latest_run_id=OLD.id;
END;
"""

# A dispatch row and its run are created in the same transaction. Read the most
# recent admissions using the endpoint index, including older active revisions.
_RUNS = """
SELECT w.id, w.workflow_id, w.status, w.created, w.finished, d.revision,
       b.version AS workflow_version, b.definition,
       CASE WHEN length(CAST(w.snapshot AS BLOB)) <= :max_size THEN w.snapshot END AS snapshot,
       s.schedule_id, s.number AS schedule_number, t.state, t.author
FROM studio_deployment_runs d
JOIN workflow_runs w ON w.id=d.run_id AND w.workspace=d.workspace
JOIN studio_blueprints b ON b.workflow_id=w.workflow_id AND b.workspace=d.workspace
LEFT JOIN studio_schedule_runs s ON s.run_id=d.run_id AND s.workspace=d.workspace
LEFT JOIN studio_health_decisions t ON t.run_id=d.run_id AND t.policy_version=:version
WHERE d.workspace=:workspace AND d.name=:name AND (w.finished IS NULL OR w.finished>=:cutoff)
    AND allowed(w.workflow_id)
ORDER BY d.rowid DESC LIMIT :sample
"""


class PolicyChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    base_version: int = Field(ge=0, le=2**31 - 1)
    require_output: bool = True
    required_text: str = Field(default="", max_length=160)
    forbidden_text: str = Field(default="", max_length=160)
    max_latency_ms: int | None = Field(default=None, ge=1, le=86_400_000)
    max_cost_usd: float | None = Field(default=None, gt=0, le=1_000_000, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_rules(self) -> PolicyChange:
        if self.forbidden_text and self.forbidden_text.casefold() in self.required_text.casefold():
            raise ValueError("Required text cannot include forbidden text.")
        return self


class Triage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    token: str = Field(pattern=r"^[a-f0-9]{64}$")
    action: Literal["acknowledge", "resolve"]
    note: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def check_note(self) -> Triage:
        if self.action == "resolve" and not self.note:
            raise ValueError("Include a note explaining the resolution.")
        return self


_DEFAULT = {
    "version": 0,
    "author": None,
    "created": None,
    **PolicyChange(base_version=0).model_dump(exclude={"base_version"}),
}


def _policies(db: sqlite3.Connection, workspace: str, name: str, limit: int = 1) -> list[dict]:
    rows = db.execute(
        """SELECT version, author, created, rules FROM studio_health_policies
           WHERE workspace=? AND name=? ORDER BY version DESC LIMIT ?""",
        (workspace, name, limit),
    )
    values = [
        {
            "version": r["version"],
            "author": r["author"],
            "created": r["created"],
            **json.loads(r["rules"]),
        }
        for r in rows
    ]
    if len(values) < limit:
        values.append(_DEFAULT)
    return values


def _head(
    db: sqlite3.Connection, settings: StudioSettings, workspace: str, name: str
) -> sqlite3.Row:
    row = db.execute(
        """SELECT * FROM studio_deployments WHERE workspace=? AND name=?
           ORDER BY revision DESC LIMIT 1""",
        (workspace, name),
    ).fetchone()
    if not row or not settings.workflow_allowed(
        workspace, json.loads(row["candidate"])["workflow_id"]
    ):
        raise HTTPException(404, "Deployment unavailable.")
    return row


def _check(row: sqlite3.Row, policy: dict, duration: float) -> tuple[list[str], float | None]:
    if row["status"] == "failed":
        return ["Execution failed"], None
    if row["status"] != "completed":
        return [], None
    if row["snapshot"] is None:
        return ["Result too large to verify"], None
    nodes = json.loads(row["snapshot"])["nodes"]
    definition = json.loads(row["definition"])["nodes"]
    used = {key for n in definition for key in n["depends_on"]}
    outputs = [
        (nodes.get(n["id"], {}).get("output") or "").casefold()
        for n in definition
        if n["id"] not in used
    ]
    prices = [nodes.get(n["id"], {}).get("cost_usd") for n in definition]
    # Prices are USD decimals. A $0.10 and a $0.20 call meet a $0.30 ceiling.
    cost = (
        float(sum(Decimal(str(p)) for p in prices))
        if all(type(p) in (int, float) and 0 <= p <= 2**53 - 1 for p in prices)
        else None
    )
    reasons = []
    if policy["require_output"] and any(not output.strip() for output in outputs):
        reasons.append("Empty final output")
    if policy["required_text"] and not any(
        policy["required_text"].casefold() in output for output in outputs
    ):
        reasons.append("Required text missing")
    if policy["forbidden_text"] and any(
        policy["forbidden_text"].casefold() in output for output in outputs
    ):
        reasons.append("Forbidden text found")
    if policy["max_latency_ms"] is not None and duration > policy["max_latency_ms"]:
        reasons.append("Latency limit exceeded")
    if policy["max_cost_usd"] is not None:
        if cost is None:
            reasons.append("Cost unavailable")
        elif cost > policy["max_cost_usd"]:
            reasons.append("Cost limit exceeded")
    return reasons, cost


def _request(row: sqlite3.Row, policy: dict, now: float) -> dict:
    duration = max(0.0, round(1000 * ((row["finished"] or now) - row["created"]), 3))
    reasons, cost = _check(row, policy, duration)
    verdict = {"queued": "active", "running": "active", "cancelled": "cancelled"}.get(
        row["status"], "breach" if reasons else "pass"
    )
    return {
        **{
            k: row[k]
            for k in (
                "id",
                "revision",
                "workflow_id",
                "workflow_version",
                "finished",
                "status",
                "schedule_id",
                "schedule_number",
            )
        },
        "started": row["created"],
        "duration_ms": duration,
        "cost_usd": cost,
        "verdict": verdict,
        "reasons": reasons,
        "triage": row["state"],
    }


def _stats(runs: list[dict]) -> dict:
    counts = Counter(r["verdict"] for r in runs)
    completed = sorted(r["duration_ms"] for r in runs if r["status"] == "completed")
    decided = counts["pass"] + counts["breach"]
    return {
        "total": len(runs),
        "passed": counts["pass"],
        "breached": counts["breach"],
        "active": counts["active"],
        "cancelled": counts["cancelled"],
        "pass_pct": round(100 * counts["pass"] / decided, 2) if decided else None,
        "p95_ms": completed[math.ceil(0.95 * len(completed)) - 1] if completed else None,
    }


def _incident(
    scope: str, name: str, version: int, runs: list[dict], owner: str | None
) -> dict | None:
    issues = [r for r in runs if r["verdict"] == "breach" and r["triage"] != "resolved"]
    if not issues:
        return None
    issues.sort(key=lambda r: r["finished"], reverse=True)
    # A concurrent completion, changed policy, deleted run or another operator's
    # decision invalidates this snapshot. Successful runs do not block triage.
    token = digest([scope, name, version, [(r["id"], r["triage"]) for r in issues]])
    return {
        "token": token,
        "status": "acknowledged" if owner else "open",
        "acknowledged_by": owner,
        "count": len(issues),
        "latest_run_id": issues[0]["id"],
        "opened": issues[-1]["finished"],
        "updated": issues[0]["finished"],
        "reasons": list(dict.fromkeys(reason for r in issues for reason in r["reasons"])),
    }


def _sample(
    db: sqlite3.Connection, settings: StudioSettings, head: sqlite3.Row, version: int, now: float
) -> sqlite3.Cursor:
    """Read a bounded sample and one more row to signal a partial history."""
    scope, name = head["workspace"], head["name"]
    cutoff = now - settings.retention_days * 86400
    return db.execute(
        _RUNS,
        dict(
            workspace=scope,
            name=name,
            version=version,
            cutoff=cutoff,
            sample=_REQUESTS + 1,
            max_size=_SNAPSHOT_LIMIT,
        ),
    )


def _draft(
    db: sqlite3.Connection, settings: StudioSettings, head: sqlite3.Row, body: PolicyChange
) -> tuple[dict, dict]:
    if any(settings.redact(v) != v for v in (body.required_text, body.forbidden_text)):
        raise HTTPException(422, "Remove sensitive text from the policy.")
    current = _policies(db, head["workspace"], head["name"])[0]
    if current["version"] != body.base_version:
        raise HTTPException(409, "The checks changed. Refresh before editing.")
    return current, body.model_dump(exclude={"base_version"})


def _preview(
    db: sqlite3.Connection,
    settings: StudioSettings,
    head: sqlite3.Row,
    body: PolicyChange,
    now: float,
) -> dict:
    """Compare both rulesets against precisely the same visible request records."""
    current, draft = _draft(db, settings, head, body)
    runs: list[dict] = []
    proposed: list[dict] = []
    partial = False
    changes: Counter[str] = Counter()
    for row in _sample(db, settings, head, current["version"], now):
        if len(runs) == _REQUESTS:
            partial = True
            break
        before = _request(row, current, now)
        after = _request(row, draft, now)
        if before["verdict"] != after["verdict"]:
            change = "new_breach" if after["verdict"] == "breach" else "cleared"
        elif before["reasons"] != after["reasons"]:
            change = "changed_reasons"
        else:
            change = "unchanged"
        changes[change] += 1
        runs.append(
            {
                **before,
                "change": change,
                "draft_verdict": after["verdict"],
                "draft_reasons": after["reasons"],
            }
        )
        proposed.append(after)
    return {
        "name": head["name"],
        "revision": head["revision"],
        "as_of": now,
        "base_version": body.base_version,
        "partial": partial,
        "current": _stats(runs),
        "draft": _stats(proposed),
        "new_breaches": changes["new_breach"],
        "cleared": changes["cleared"],
        "changed_reasons": changes["changed_reasons"],
        "runs": runs,
    }


def _assess(
    db: sqlite3.Connection,
    settings: StudioSettings,
    head: sqlite3.Row,
    now: float,
    *,
    detail: bool = False,
) -> dict:
    scope, name = head["workspace"], head["name"]
    cutoff = now - settings.retention_days * 86400
    policies = _policies(db, scope, name, _HISTORY if detail else 1)
    policy = policies[0]
    # Server redactions may have changed since an earlier edit. Apply them on
    # the way out, while evaluating against the actual stored checks.
    public = [
        {
            **p,
            "required_text": settings.redact(p["required_text"]),
            "forbidden_text": settings.redact(p["forbidden_text"]),
        }
        for p in policies
    ]
    rows = _sample(db, settings, head, policy["version"], now)
    runs: list[dict] = []
    owner = None
    partial = False
    for row in rows:
        if len(runs) == _REQUESTS:
            partial = True
            break
        run = _request(row, policy, now)
        runs.append(run)
        if run["triage"] == "acknowledged" and run["verdict"] == "breach":
            owner = row["author"]
    incident = _incident(scope, name, policy["version"], runs, owner)
    stats = _stats(runs)
    candidate = json.loads(head["candidate"])
    summary = {
        **{key: candidate[key] for key in ("workflow_id", "workflow_version", "workflow_name")},
        "name": name,
        "revision": head["revision"],
        "paused": bool(head["paused"]),
        "policy": public[0],
        "health": "degraded" if incident else "idle" if stats["pass_pct"] is None else "healthy",
        "incident": incident,
        "partial": partial,
        "last_run": runs[0] if runs else None,
        "recent_verdicts": [r["verdict"] for r in runs[:20]],
        **stats,
    }
    if not detail:
        return summary
    revisions = defaultdict(list)
    for run in runs:
        revisions[run["revision"]].append(run)
    history = db.execute(
        """SELECT e.action, e.author, e.created, e.note, e.policy_version, e.count, e.latest_run_id
           FROM studio_health_events e JOIN workflow_runs w
           ON w.id=e.latest_run_id AND w.workspace=e.workspace
           WHERE e.workspace=? AND e.name=? AND w.finished>=? AND allowed(w.workflow_id)
           ORDER BY e.id DESC LIMIT ?""",
        (scope, name, cutoff, _HISTORY),
    )
    return {
        **summary,
        "as_of": now,
        "runs": runs,
        "revisions": [
            {"revision": n, "workflow_version": group[0]["workflow_version"], **_stats(group)}
            for n, group in sorted(revisions.items(), reverse=True)
        ],
        "history": [dict(item, note=settings.redact(item["note"])) for item in history],
        "policies": public,
    }


def _health_index(
    db: sqlite3.Connection, settings: StudioSettings, scope: str, now: float
) -> dict[str, Any]:
    rows = db.execute(
        """SELECT d.* FROM studio_deployments d WHERE d.workspace=? AND NOT EXISTS (
            SELECT 1 FROM studio_deployments newer WHERE newer.workspace=d.workspace
            AND newer.name=d.name AND newer.revision>d.revision
        ) ORDER BY d.name""",
        (scope,),
    )
    endpoints: list[dict] = []
    for row in rows:
        if not settings.workflow_allowed(scope, json.loads(row["candidate"])["workflow_id"]):
            continue
        if len(endpoints) == _ENDPOINTS:
            return {"as_of": now, "endpoints": endpoints, "partial": True}
        endpoints.append(_assess(db, settings, row, now))
    return {"as_of": now, "endpoints": endpoints, "partial": False}


def mount_health(app: Any, settings: StudioSettings, authorize: Callable) -> None:
    with settings.connect() as db:
        db.executescript(_SCHEMA)
    router = APIRouter(prefix="/studio/api")
    viewer = Depends(authorize("viewer"))
    operator = Depends(authorize("operator"))

    def begin(db: sqlite3.Connection, workspace: str, *, write: bool = False) -> None:
        db.create_function("allowed", 1, lambda wid: settings.workflow_allowed(workspace, wid))
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")

    @router.get("/health")
    def index(person: Identity = viewer) -> dict:
        with settings.connect() as db:
            begin(db, person.workspace)
            return _health_index(db, settings, person.workspace, time.time())

    @router.get("/status")
    def status(person: Identity = viewer) -> Any:
        from runefleet.status import summarize

        # A dispatch between independent reads could appear on one side only.
        # Take both views at one timestamp within the same SQLite snapshot.
        with settings.connect() as db:
            begin(db, person.workspace)
            now = time.time()
            health = _health_index(db, settings, person.workspace, now)
            schedules = schedule_index(db, settings, person.workspace, now)
        return summarize(health, schedules)

    @router.get("/status-report")
    def status_report(person: Identity = viewer) -> dict[str, str]:
        from runefleet.status import render_html

        return {"html": render_html(status(person))}

    @router.get("/health/{name}")
    def detail(name: _Name, person: Identity = viewer) -> dict:
        with settings.connect() as db:
            begin(db, person.workspace)
            head = _head(db, settings, person.workspace, name)
            return _assess(db, settings, head, time.time(), detail=True)

    @router.post("/health/{name}/preview")
    def preview(name: _Name, body: PolicyChange, person: Identity = viewer) -> dict:
        with settings.connect() as db:
            begin(db, person.workspace)
            head = _head(db, settings, person.workspace, name)
            return _preview(db, settings, head, body, time.time())

    @router.post("/health/{name}/policy", status_code=201)
    def policy(name: _Name, body: PolicyChange, person: Identity = operator) -> dict:
        scope = person.workspace
        with settings.connect() as db:
            begin(db, scope, write=True)
            head = _head(db, settings, scope, name)
            previous, rules = _draft(db, settings, head, body)
            if all(previous[key] == value for key, value in rules.items()):
                raise HTTPException(409, "Change at least one check before saving.")
            version = body.base_version + 1
            created = time.time()
            db.execute(
                """INSERT INTO studio_health_policies
                   (workspace, name, version, author, created, rules) VALUES (?, ?, ?, ?, ?, ?)""",
                (scope, name, version, person.user, created, json.dumps(rules)),
            )
            settings.audit(db, person, "health.policy", f"{name}@{version}")
            return {"version": version, "author": person.user, "created": created, **rules}

    @router.post("/health/{name}/triage", status_code=201)
    def triage(name: _Name, body: Triage, person: Identity = operator) -> dict:
        scope = person.workspace
        if settings.redact(body.note) != body.note:
            raise HTTPException(422, "Remove sensitive values from the incident note.")
        with settings.connect() as db:
            begin(db, scope, write=True)
            head = _head(db, settings, scope, name)
            now = time.time()
            snapshot = _assess(db, settings, head, now, detail=True)
            incident = snapshot["incident"]
            if not incident or incident["token"] != body.token:
                raise HTTPException(
                    409, "The incident changed. Refresh and review the latest results."
                )
            if body.action == "acknowledge" and incident["status"] == "acknowledged":
                raise HTTPException(409, "The incident is already acknowledged.")
            version = snapshot["policy"]["version"]
            state = "resolved" if body.action == "resolve" else "acknowledged"
            db.executemany(
                """INSERT OR REPLACE INTO studio_health_decisions
                   (run_id, policy_version, state, author) VALUES (?, ?, ?, ?)""",
                [
                    (r["id"], version, state, person.user)
                    for r in snapshot["runs"]
                    if r["verdict"] == "breach" and r["triage"] != "resolved"
                ],
            )
            event = {
                "action": body.action,
                "author": person.user,
                "created": now,
                "note": body.note,
                "policy_version": version,
                "count": incident["count"],
                "latest_run_id": incident["latest_run_id"],
            }
            db.execute(
                """INSERT INTO studio_health_events
                   (workspace, name, action, author, created, note, policy_version, count, latest_run_id)
                   VALUES (:workspace, :name, :action, :author, :created, :note, :policy_version, :count, :latest_run_id)""",
                {"workspace": scope, "name": name, **event},
            )
            settings.audit(db, person, "health." + body.action, f"{name}@{version}")
            return event

    app.include_router(router)

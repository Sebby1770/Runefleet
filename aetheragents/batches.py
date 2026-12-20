"""One transaction admits each batch to the existing durable workflow queue."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .runstore import RunConflict, RunStore, digest
from .workspace import Identity, StudioSettings

if TYPE_CHECKING:
    from .durable import RunWorker

_MAX_ROWS = 32
_SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_batches (
    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, workflow_id TEXT NOT NULL,
    name TEXT, author TEXT, created REAL NOT NULL, total INTEGER NOT NULL,
    request_hash TEXT NOT NULL, signature TEXT NOT NULL,
    UNIQUE (workspace, request_hash)
);
CREATE INDEX IF NOT EXISTS batches_latest ON studio_batches(workspace, created DESC);
CREATE TABLE IF NOT EXISTS studio_batch_rows (
    batch_id TEXT NOT NULL REFERENCES studio_batches(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    run_id TEXT UNIQUE NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
    PRIMARY KEY(batch_id, position)
);
CREATE TRIGGER IF NOT EXISTS batch_expiry AFTER DELETE ON studio_batch_rows
WHEN NOT EXISTS (SELECT 1 FROM studio_batch_rows WHERE batch_id=OLD.batch_id)
BEGIN
    UPDATE studio_batches SET name=NULL, author=NULL WHERE id=OLD.batch_id;
END;
"""

# Retain request signatures after deletion so a retry never launches paid work again.
# Prompts and outputs only live in the original runs, including during retention cleanup.
_LOOKUP = """
    SELECT b.*, p.version, p.definition FROM studio_batches AS b
    JOIN studio_blueprints AS p ON p.workspace=b.workspace AND p.workflow_id=b.workflow_id
    WHERE b.workspace=? AND b.name IS NOT NULL AND EXISTS (
        SELECT 1 FROM studio_batch_rows AS r JOIN workflow_runs AS w ON w.id=r.run_id
        WHERE r.batch_id=b.id AND w.workspace=b.workspace AND (w.finished IS NULL OR w.finished>=?)
    )
"""
_COUNT_FIELDS = ("queued", "running", "completed", "failed", "cancelled")


class CreateBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_key: str = Field(min_length=1, max_length=160, pattern=r"^\S+$")
    workflow_id: str = Field(pattern=r"^bp-[a-f0-9]{32}-v[1-9][0-9]{0,9}$")
    name: str = Field(min_length=1, max_length=80, pattern=r"^[^\r\n]+$")
    prompts: list[Annotated[str, Field(min_length=1, max_length=4000)]] = Field(
        min_length=1, max_length=_MAX_ROWS
    )

    @field_validator("name")
    @classmethod
    def nonempty(cls, name: str) -> str:
        if not name.strip():
            raise ValueError("Name the batch.")
        return name.strip()

    @field_validator("prompts")
    @classmethod
    def check_prompts(cls, prompts: list[str]) -> list[str]:
        if not all(p.strip() for p in prompts):
            raise ValueError("Each row needs a prompt.")
        return prompts


def _row(state: dict, outputs: list[str]) -> dict:
    nodes = state["nodes"]
    prices = [item.get("cost_usd") for item in nodes.values()]
    return {
        "run_id": state["id"],
        "prompt": state["prompt"],
        "status": state["status"],
        "duration": state["duration"],
        "error": state["error"],
        "outputs": {
            key: nodes[key]["output"] for key in outputs if nodes[key]["status"] == "completed"
        },
        "cost_usd": sum(prices) if None not in prices else None,
        "tokens": sum(item.get("tokens", 0) for item in nodes.values()),
    }


def _batch(db: sqlite3.Connection, batch: sqlite3.Row, cutoff: float, *, detail: bool) -> dict:
    """Return ordered results or light summary counts under one SQLite snapshot."""
    definition = json.loads(batch["definition"])
    result = {
        k: batch[k] for k in ("id", "name", "workflow_id", "version", "author", "created", "total")
    }
    result["workflow_name"] = definition["name"]
    dependencies = {key for n in definition["nodes"] for key in n["depends_on"]}
    outputs = [n["id"] for n in definition["nodes"] if n["id"] not in dependencies]
    columns = "r.position, w.status, w.snapshot" if detail else "w.status"
    records = db.execute(
        f"""SELECT {columns} FROM studio_batch_rows AS r JOIN workflow_runs AS w ON w.id=r.run_id
            WHERE r.batch_id=? AND w.workspace=? AND (w.finished IS NULL OR w.finished>=?)
            ORDER BY r.position""",
        (batch["id"], batch["workspace"], cutoff),
    ).fetchall()
    counts = Counter(row["status"] for row in records)
    result.update(
        {key: counts[key] for key in _COUNT_FIELDS}, expired=batch["total"] - len(records)
    )
    if detail:
        rows = {row["position"]: _row(json.loads(row["snapshot"]), outputs) for row in records}
        result["rows"] = [rows.get(i, {"status": "expired"}) for i in range(batch["total"])]
        result["output_ids"] = outputs
    return result


def _lookup(
    db: sqlite3.Connection, settings: StudioSettings, workspace: str, key: str, cutoff: float
) -> sqlite3.Row:
    row = db.execute(_LOOKUP + " AND b.id=?", (workspace, cutoff, key)).fetchone()
    if row is None or not settings.workflow_allowed(workspace, row["workflow_id"]):
        raise HTTPException(404, "Batch unavailable or expired.")
    return row


def _cutoff(settings: StudioSettings) -> float:
    return time.time() - settings.retention_days * 86400


def _enqueue(store: RunStore, person: Identity, request: CreateBatch, entry: dict) -> dict:
    settings = store.settings
    scope = person.workspace
    request_hash = digest(request.request_key)
    signature = digest([person.user, request.model_dump()])
    if any(settings.redact(v) != v for v in [request.name, *request.prompts]):
        raise HTTPException(422, "Remove sensitive values from the batch before running it.")
    with store.connect(write=True) as db:
        cutoff = _cutoff(settings)
        prior = db.execute(
            "SELECT id,signature FROM studio_batches WHERE workspace=? AND request_hash=?",
            (scope, request_hash),
        ).fetchone()
        if prior:
            if prior["signature"] != signature:
                raise RunConflict("The batch request key belongs to different inputs.")
            key = prior["id"]
        else:
            key = uuid4().hex
            db.execute(
                """INSERT INTO studio_batches
                   (id, workspace, workflow_id, name, author, created, total, request_hash, signature)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    key,
                    scope,
                    request.workflow_id,
                    request.name,
                    person.user,
                    time.time(),
                    len(request.prompts),
                    request_hash,
                    signature,
                ),
            )
            for index, prompt in enumerate(request.prompts):
                # A space keeps internal keys out of the public /runs request-key namespace.
                run = store.create_in(db, person, entry, prompt, f"batch {key} {index}")
                db.execute(
                    "INSERT INTO studio_batch_rows(batch_id,position,run_id) VALUES (?,?,?)",
                    (key, index, run["id"]),
                )
            settings.audit(db, person, "batch.created", key)
        batch = _lookup(db, settings, scope, key, cutoff)
        return _batch(db, batch, cutoff, detail=True)


def mount_batches(
    app: Any, settings: StudioSettings, authorize: Callable, worker: RunWorker
) -> None:
    store = worker.store
    with store.connect() as db:
        db.executescript(_SCHEMA)
    router = APIRouter(prefix="/studio/api/batches")
    viewer = Depends(authorize("viewer"))
    operator = Depends(authorize("operator"))
    limit = min(_MAX_ROWS, settings.max_active * 8)

    @router.post("", status_code=202)
    async def submit(request: CreateBatch, person: Identity = operator) -> dict:
        if len(request.prompts) > limit:
            raise HTTPException(422, f"Use at most {limit} rows in this workspace.")
        try:
            entry, _ = await worker.resolve(person.workspace, request.workflow_id)
            result = await asyncio.to_thread(_enqueue, store, person, request, entry)
        except KeyError:
            raise HTTPException(404, "Workflow unavailable.") from None
        except RunConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except OverflowError as exc:
            raise HTTPException(429, "The queue is full. No rows started. Retry later.") from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        worker.start()
        return result

    @router.get("")
    def batches(person: Identity = viewer) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            since = _cutoff(settings)
            recent = db.execute(
                _LOOKUP + " ORDER BY b.created DESC LIMIT 30", (person.workspace, since)
            )
            return {
                "limit": limit,
                "batches": [
                    _batch(db, row, since, detail=False)
                    for row in recent
                    if settings.workflow_allowed(person.workspace, row["workflow_id"])
                ],
            }

    @router.get("/{batch_id}")
    def detail(batch_id: str, person: Identity = viewer) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            since = _cutoff(settings)
            batch = _lookup(db, settings, person.workspace, batch_id, since)
            return _batch(db, batch, since, detail=True)

    @router.post("/{batch_id}/cancel")
    def cancel(batch_id: str, person: Identity = operator) -> dict:
        with store.connect(write=True) as db:
            since = _cutoff(settings)
            batch = _lookup(db, settings, person.workspace, batch_id, since)
            active = db.execute(
                """SELECT r.run_id FROM studio_batch_rows AS r JOIN workflow_runs AS w ON w.id=r.run_id
                   WHERE r.batch_id=? AND w.workspace=? AND w.status IN ('queued','running')""",
                (batch_id, person.workspace),
            ).fetchall()
            for row in active:
                store.cancel_in(db, person, row["run_id"])
            if active:
                settings.audit(db, person, "batch.cancelled", batch_id)
            return _batch(db, batch, since, detail=True)

    app.include_router(router)

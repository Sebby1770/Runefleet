"""A read-only workspace timeline over the existing Studio audit log."""

from __future__ import annotations

import re
import sqlite3
import time
from bisect import bisect_right
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query

from .workspace import Identity, StudioSettings

_SAMPLE = 2000
_BUCKETS = {24: 24, 168: 28, 720: 30, 2160: 30}
_ENDPOINT = r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$"
_ID = re.compile(r"[a-f0-9]{32}")
_WORKFLOW = re.compile(r"bp-[a-f0-9]{32}-v[1-9][0-9]*")

# Bound the source before joining. Read metadata only, never snapshots, notes,
# prompts, profiles, test values or the JSON stored for a deployment.
_RECENT = """
WITH recent AS (
    SELECT id, at, actor, action, subject
    FROM studio_audit
    WHERE workspace=:scope AND at>=:start AND at<=:end
    ORDER BY at DESC, id DESC LIMIT :sample
)
SELECT a.*, w.workflow_id AS run_workflow, w.finished AS run_finished,
       d.name AS run_endpoint, s.endpoint AS schedule_endpoint,
       b.workflow_id AS batch_workflow, b.name IS NOT NULL AS batch_available,
       t.workflow_id AS report_workflow, h.endpoint AS rehearsal_endpoint,
       h.workflow_id AS recorded, h.candidate_id AS proposed, h.name IS NOT NULL AS rehearsed,
       x.baseline_id AS baseline, x.candidate_id AS candidate, x.name IS NOT NULL AS tested
FROM recent AS a
LEFT JOIN workflow_runs w ON a.action LIKE 'run.%' AND w.id=a.subject AND w.workspace=:scope
LEFT JOIN studio_deployment_runs d ON d.run_id=w.id AND d.workspace=:scope
LEFT JOIN studio_schedules s ON a.action LIKE 'schedule.%' AND s.workspace=:scope
    AND s.id=substr(a.subject,1,32)
LEFT JOIN studio_batches b ON a.action LIKE 'batch.%' AND b.id=a.subject AND b.workspace=:scope
LEFT JOIN studio_test_reports t ON a.action LIKE 'test_report.%' AND t.id=a.subject
    AND t.workspace=:scope
LEFT JOIN studio_rehearsals h ON a.action LIKE 'rehearsal.%' AND h.id=a.subject
    AND h.workspace=:scope
LEFT JOIN studio_experiments x ON a.action LIKE 'experiment.%' AND x.id=a.subject
    AND x.workspace=:scope
ORDER BY a.at DESC, a.id DESC
"""


def _target(row: sqlite3.Row, family: str, cutoff: float) -> tuple[str | None, str | None]:
    """Resolve only recognized Studio routes. The destination rechecks its own access."""
    subject = row["subject"]
    if family in ("deployment", "health", "launch"):
        name, sep, detail = subject.partition("@")
        if sep and len(name) <= 48 and re.fullmatch(_ENDPOINT, name):
            page = {"deployment": "deployments", "health": "monitoring", "launch": "launches"}[
                family
            ]
            _, _, key = detail.partition("/")
            if family == "launch" and _ID.fullmatch(key):
                return name, f"{page}/{name}/{key}"
            return name, f"{page}/{name}"
    if family in ("blueprint", "package") and _WORKFLOW.fullmatch(subject):
        return None, f"packages/{subject}"
    if family == "schedule" and row["schedule_endpoint"]:
        key = subject.split("/")[0]
        if _ID.fullmatch(key):
            return row["schedule_endpoint"], f"schedules/{key}"
    if not _ID.fullmatch(subject):
        return None, None
    if family == "run" and row["run_workflow"]:
        visible = row["run_finished"] is None or row["run_finished"] >= cutoff
        return row["run_endpoint"], f"runs/{subject}" if visible else None
    if family == "rehearsal":
        return row["rehearsal_endpoint"], f"rehearsals/{subject}" if row["rehearsed"] else None
    if family == "experiment" and row["tested"]:
        return None, f"experiments/{subject}"
    if family == "batch" and row["batch_available"]:
        return None, f"batches/{subject}"
    if family == "test_report" and row["report_workflow"]:
        return None, f"tests/report/{subject}"
    if family in ("review", "discussion"):
        return None, f"review/{subject}/evidence"
    return None, None


def _event(
    row: sqlite3.Row, settings: StudioSettings, scope: str, cutoff: float
) -> dict[str, Any] | None:
    workflows = (
        "run_workflow",
        "batch_workflow",
        "report_workflow",
        "recorded",
        "proposed",
        "baseline",
        "candidate",
    )
    if any(row[k] and not settings.workflow_allowed(scope, row[k]) for k in workflows):
        return None
    if row["action"].startswith(("blueprint.", "package.")) and not settings.workflow_allowed(
        scope, row["subject"]
    ):
        return None
    action = settings.redact(row["action"])
    family = action.partition(".")[0]
    subject = settings.redact(row["subject"])
    endpoint, route = _target(row, family, cutoff)
    if (
        subject != row["subject"]
        or action != row["action"]
        or (endpoint and settings.redact(endpoint) != endpoint)
    ):
        endpoint = route = None
    return {
        "id": row["id"],
        "at": row["at"],
        "actor": settings.redact(row["actor"]),
        "family": family,
        "action": action,
        "subject": subject,
        "endpoint": endpoint,
        "route": route,
    }


def mount_activity(app: Any, settings: StudioSettings, authorize: Callable) -> None:
    router = APIRouter(prefix="/studio/api")
    viewer = Depends(authorize("viewer"))

    @router.get("/activity")
    def activity(
        hours: int = 168,
        limit: Annotated[int, Query(ge=1, le=100)] = 40,
        before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
        as_of: Annotated[float | None, Query(gt=0, allow_inf_nan=False)] = None,
        family: Annotated[str | None, Query(max_length=80)] = None,
        action: Annotated[str | None, Query(max_length=120)] = None,
        actor: Annotated[str | None, Query(max_length=160)] = None,
        endpoint: Annotated[str | None, Query(max_length=48, pattern=_ENDPOINT)] = None,
        q: Annotated[str, Query(max_length=160)] = "",
        bucket: Annotated[int | None, Query(ge=0)] = None,
        fit: bool = False,
        person: Identity = viewer,
    ) -> dict:
        if hours not in _BUCKETS:
            raise HTTPException(422, "Choose 24, 168, 720 or 2160 hours.")
        count = _BUCKETS[hours]
        if bucket is not None and bucket >= count:
            raise HTTPException(422, "Choose a time interval in the current window.")
        now = time.time()
        end = min(as_of, now) if as_of is not None else now
        start = end - hours * 3600
        cutoff = now - settings.retention_days * 86400
        scope = person.workspace
        with settings.connect() as db:
            rows = db.execute(
                _RECENT,
                {"scope": scope, "start": max(start, cutoff), "end": end, "sample": _SAMPLE + 1},
            ).fetchall()
        # Filter the same public values that are shown to the viewer. Secret
        # fragments must not be discoverable through search, facets or counts.
        events = [
            event for row in rows[:_SAMPLE] if (event := _event(row, settings, scope, cutoff))
        ]
        # Fit to visible history *before* applying filters. Adjacent bars keep
        # identical boundaries when zooming into a family, actor or endpoint.
        left, right = start, end
        if fit and events and events[0]["at"] - events[-1]["at"] >= 1:
            left, right = events[-1]["at"], events[0]["at"]
        interval = (right - left) / count
        edges = [left + i * interval for i in range(count)] + [right]
        buckets = [
            {"start": lo, "end": hi, "count": 0} for lo, hi in zip(edges, edges[1:], strict=False)
        ]
        facets = {
            field + "s": sorted({e[field] for e in events if e[field]}, key=str.casefold)
            for field in ("actor", "endpoint", "action")
        }
        facets["families"] = sorted({e["family"] for e in events})
        filters = {"actor": actor, "action": action, "family": family, "endpoint": endpoint}
        terms = q.casefold().split()
        matches = []
        for event in events:
            if any(value is not None and event[k] != value for k, value in filters.items()):
                continue
            if terms:
                text = " ".join(
                    event[k] or "" for k in ("action", "actor", "subject", "endpoint")
                ).casefold()
                if any(term not in text for term in terms):
                    continue
            index = min(count - 1, bisect_right(edges, event["at"]) - 1)
            buckets[index]["count"] += 1
            if bucket is None or bucket == index:
                matches.append(event)
        offset = 0
        if before is not None:
            offset = next((i + 1 for i, event in enumerate(matches) if event["id"] == before), 0)
            if not offset:
                raise HTTPException(409, "This page has changed. Refresh activity and try again.")
        page = matches[offset : offset + limit]
        return {
            "as_of": end,
            "hours": hours,
            "sampled": len(events),
            "partial": len(rows) > _SAMPLE,
            "total": len(matches),
            "events": page,
            "buckets": buckets,
            **facets,
            "next_before": page[-1]["id"] if offset + limit < len(matches) else None,
        }

    app.include_router(router)

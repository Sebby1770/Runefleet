"""Versioned endpoint safeguards and review of pinned promotion evidence."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import deployments, rehearsals
from .blueprint_api import BlueprintStore, _entry
from .deployments import _Key, _Name
from .health import _policies
from .runstore import RunConflict, RunStore, digest
from .test_lab import _find_report
from .workspace import Identity, StudioSettings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_launch_rules (
    workspace TEXT NOT NULL, endpoint TEXT NOT NULL, version INTEGER NOT NULL,
    author TEXT NOT NULL, created REAL NOT NULL, rules TEXT NOT NULL,
    PRIMARY KEY(workspace, endpoint, version)
);
CREATE TABLE IF NOT EXISTS studio_launch_reviews (
    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, endpoint TEXT NOT NULL,
    report_id TEXT NOT NULL, workflow_id TEXT NOT NULL, workflow_version INTEGER NOT NULL,
    revision INTEGER NOT NULL, rules_version INTEGER NOT NULL, policy_version INTEGER NOT NULL,
    rehearsal_id TEXT, binding TEXT NOT NULL, superseded INTEGER NOT NULL DEFAULT 0,
    requested_by TEXT NOT NULL, requested_at REAL NOT NULL, request_note TEXT NOT NULL,
    decision TEXT, decided_by TEXT, decided_at REAL, decision_note TEXT, applied_revision INTEGER,
    FOREIGN KEY(workspace, endpoint, rules_version) REFERENCES studio_launch_rules,
    FOREIGN KEY(workspace, endpoint, revision) REFERENCES studio_deployments
);
CREATE INDEX IF NOT EXISTS launch_history ON studio_launch_reviews(workspace,requested_at DESC);
CREATE INDEX IF NOT EXISTS launch_candidate ON studio_launch_reviews(workspace,endpoint,report_id,requested_at DESC);
CREATE INDEX IF NOT EXISTS launch_workflow ON studio_launch_reviews(workspace,workflow_id);
CREATE TABLE IF NOT EXISTS studio_launch_commands (
    workspace TEXT NOT NULL, request_hash TEXT NOT NULL, signature TEXT NOT NULL,
    result TEXT NOT NULL, PRIMARY KEY(workspace,request_hash)
);
"""

# The test lab mounts after deployments. Register this trigger when the first
# review is requested, inside its transaction. A later failed report must not
# resurrect the previous approval when its own evidence gets deleted.
_SUPERSEDE = """
CREATE TRIGGER IF NOT EXISTS launch_superseded AFTER INSERT ON studio_test_reports
BEGIN
    UPDATE studio_launch_reviews SET superseded=1
    WHERE workspace=NEW.workspace AND workflow_id=NEW.workflow_id
      AND applied_revision IS NULL AND superseded=0
      AND report_id IN (SELECT id FROM studio_test_reports
          WHERE workspace=NEW.workspace AND suite_id=NEW.suite_id AND suite_version=NEW.suite_version);
END;
"""

# A first advisory rehearsal after approval must also supersede the review,
# even if it is entirely purged before the next preflight.
_REHEARSED = """
CREATE TRIGGER IF NOT EXISTS launch_rehearsed AFTER INSERT ON studio_rehearsals
BEGIN
    UPDATE studio_launch_reviews SET superseded=1
    WHERE workspace=NEW.workspace AND endpoint=NEW.endpoint AND workflow_id=NEW.candidate_id
      AND applied_revision IS NULL AND superseded=0;
END;
"""

_REDACT = {
    "author",
    "workflow_name",
    "suite_name",
    "name",
    "requested_by",
    "request_note",
    "decided_by",
    "decision_note",
}
_LIMIT = 50
_Id = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]


class _Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_key: _Key


class ChangeRules(_Command):
    base_version: int = Field(ge=0, le=2**31 - 1)
    require_rehearsal: bool = False
    min_samples: int = Field(default=1, ge=1, le=10)
    max_age_hours: int | None = Field(default=None, ge=1, le=8760)
    require_approval: bool = False


class _Note(_Command):
    note: str = Field(min_length=1, max_length=500)

    @field_validator("note")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Enter a review note.")
        return value.strip()


class RequestReview(_Note):
    report_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    token: str = Field(pattern=r"^[a-f0-9]{64}$")


class DecideReview(_Note):
    action: Literal["approve", "reject", "withdraw"]


_DEFAULT = {
    "version": 0,
    "created": None,
    "author": None,
    **ChangeRules(base_version=0, request_key="default").model_dump(
        exclude={"request_key", "base_version"}
    ),
}


def _rules(
    db: sqlite3.Connection, settings: StudioSettings, scope: str, endpoint: str, limit: int = 1
) -> list[dict]:
    rows = db.execute(
        """SELECT version, author, created, rules FROM studio_launch_rules
        WHERE workspace=? AND endpoint=? ORDER BY version DESC LIMIT ?""",
        (scope, endpoint, limit),
    )
    return [
        {
            "version": row["version"],
            "author": settings.redact(row["author"]),
            "created": row["created"],
            **json.loads(row["rules"]),
        }
        for row in rows
    ] or [_DEFAULT]


def enforce(
    db: sqlite3.Connection,
    blueprints: BlueprintStore,
    person: Identity,
    head: sqlite3.Row,
    candidate: dict,
    token: str | None,
) -> None:
    """Called only inside the deployment write transaction, after suite checks."""
    endpoint = head["name"]
    rules = _rules(db, blueprints.settings, person.workspace, endpoint)[0]
    if not (
        token or rules["require_rehearsal"] or rules["require_approval"] or rules["max_age_hours"]
    ):
        return
    view = _Launches(db, blueprints, person)
    result = view.preflight(endpoint, candidate["report_id"], head=head, candidate=candidate)
    if token and token != result["token"]:
        raise RunConflict("Launch checks changed. Refresh the preflight before promoting.")
    if result["verdict"] != "ready":
        raise RunConflict(
            " ".join(c["message"] for c in result["checks"] if c["status"] in ("hold", "pending"))
        )
    if rules["require_approval"]:
        db.execute(
            "UPDATE studio_launch_reviews SET applied_revision=? WHERE workspace=? AND id=?",
            (head["revision"] + 1, person.workspace, result["review"]["id"]),
        )


def mount_launches(
    app: Any, store: RunStore, blueprints: BlueprintStore, authorize: Callable, handled: Callable
) -> None:
    with store.connect() as db:
        db.executescript(_SCHEMA)
    router = APIRouter(prefix="/studio/api/launches")
    viewer = Depends(authorize("viewer"))
    admin = Depends(authorize("admin"))
    operator = Depends(authorize("operator"))

    @router.get("")
    def index(person: Identity = viewer) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            return _Launches(db, blueprints, person).overview()

    @router.get("/{endpoint}")
    def detail(endpoint: _Name, person: Identity = viewer) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            return _Launches(db, blueprints, person).overview(endpoint)

    @router.get("/{endpoint}/preflight/{report_id}")
    def preflight(endpoint: _Name, report_id: _Id, person: Identity = viewer) -> dict:
        with store.connect() as db:
            db.execute("BEGIN")
            return _Launches(db, blueprints, person).preflight(endpoint, report_id)

    @router.get("/{endpoint}/preflight/{report_id}/brief")
    def brief(endpoint: _Name, report_id: _Id, person: Identity = viewer) -> dict:
        from runefleet.client import LaunchPreflight
        from runefleet.launch import render_brief

        return {
            "html": render_brief(
                LaunchPreflight.model_validate(preflight(endpoint, report_id, person))
            )
        }

    @router.post("/{endpoint}/rules", status_code=201)
    def rules(endpoint: _Name, request: ChangeRules, person: Identity = admin) -> dict:
        with handled(), store.connect(write=True) as db:
            return _Launches(db, blueprints, person).change(endpoint, request)

    @router.post("/{endpoint}/reviews", status_code=201)
    def request_review(
        endpoint: _Name, request: RequestReview, person: Identity = operator
    ) -> dict:
        with handled(), store.connect(write=True) as db:
            return _Launches(db, blueprints, person).change(endpoint, request)

    @router.post("/{endpoint}/reviews/{review_id}", status_code=201)
    def decide_review(
        endpoint: _Name, review_id: _Id, request: DecideReview, person: Identity = viewer
    ) -> dict:
        if request.action == "withdraw":
            if not person.can("operator"):
                raise HTTPException(403, "Requires the operator role.")
        elif not person.can("approver"):
            raise HTTPException(403, "Requires the approver role.")
        with handled(), store.connect(write=True) as db:
            return _Launches(db, blueprints, person).change(endpoint, request, review_id)

    app.include_router(router)


def _check(key: str, label: str, status: str, message: str) -> dict:
    return {"key": key, "label": label, "status": status, "message": message}


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _binding(flight: dict) -> str:
    """Pin what the reviewer saw, even when a rehearsal was advisory."""
    rehearsal = flight["rehearsal"]
    return digest(
        [
            flight["endpoint"],
            flight["deployment"]["revision"],
            flight["candidate"]["report_id"],
            flight["rules"]["version"],
            flight["policy_version"],
            [rehearsal["id"], rehearsal["status"], rehearsal["verdict"], rehearsal["finished"]]
            if rehearsal
            else None,
        ]
    )


class _Launches:
    """One workspace and one SQLite snapshot for the entire operation."""

    def __init__(
        self, db: sqlite3.Connection, blueprints: BlueprintStore, person: Identity
    ) -> None:
        self.db, self.blueprints, self.person = db, blueprints, person
        self.settings, self.scope = blueprints.settings, person.workspace
        self.ctx = rehearsals._context(db, self.settings, self.scope)
        self.recent = rehearsals._Recent()

    def _public(self, value: dict) -> dict:
        return {
            key: self.settings.redact(item) if key in _REDACT and item is not None else item
            for key, item in value.items()
        }

    def _history(self, endpoint: str | None = None, limit: int = 1) -> list[sqlite3.Row]:
        params = (self.scope, self.ctx["since"], self.scope)
        if endpoint is not None:
            rows = self.db.execute(
                deployments._REVISIONS + " AND d.name=? ORDER BY d.revision DESC LIMIT ?",
                (*params, endpoint, limit),
            )
        else:
            rows = self.db.execute(
                deployments._REVISIONS
                + """ AND NOT EXISTS (
                    SELECT 1 FROM studio_deployments newer
                    WHERE newer.workspace=d.workspace AND newer.name=d.name
                    AND newer.revision>d.revision
                ) ORDER BY d.created DESC, d.name""",
                params,
            )
        history = []
        for position, row in enumerate(rows):
            if self.settings.redact(row["name"]) == row["name"] and self.settings.workflow_allowed(
                self.scope, json.loads(row["candidate"])["workflow_id"]
            ):
                history.append(row)
            elif endpoint is not None and position == 0:
                # Never treat an earlier visible revision as the current one.
                break
        if endpoint is not None and not history:
            raise HTTPException(404, "Deployment unavailable.")
        return history

    def _inspect(self, deployment: dict, report_id: str) -> tuple[dict, str | None]:
        """Use exactly the deployment eligibility query. Diagnose retained failures too."""
        graded = next(deployments._graded(self.db, self.blueprints, self.scope, report_id), None)
        if graded:
            candidate, problem = graded
        else:
            report = _find_report(self.db, self.settings, self.scope, report_id, self.ctx["since"])
            row = self.db.execute(
                """SELECT b.*,s.definition AS suite,
                   (SELECT MAX(version) FROM studio_test_suites
                    WHERE workspace=s.workspace AND id=s.id) AS latest_suite,
                   (SELECT id FROM studio_test_reports
                    WHERE workspace=s.workspace AND suite_id=s.id AND suite_version=s.version
                    AND workflow_id=b.workflow_id ORDER BY created DESC,rowid DESC LIMIT 1) AS latest_report
                FROM studio_blueprints b JOIN studio_test_suites s
                ON s.workspace=b.workspace AND s.blueprint_id=b.blueprint_id
                WHERE b.workspace=? AND b.workflow_id=? AND s.id=? AND s.version=?""",
                (self.scope, report["workflow_id"], report["suite_id"], report["suite_version"]),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Test report unavailable.")
            summary = json.loads(report["summary"])
            candidate = deployments._candidate(row, _entry(row), summary)
            if row["latest_suite"] != report["suite_version"]:
                problem = "The test suite changed. Run its latest version."
            elif row["latest_report"] != report_id:
                problem = "A newer test report exists for this version. Review the latest result."
            elif summary["failed"]:
                problem = (
                    f"{summary['failed']} of {summary['total']} test cases failed. Fix and retest."
                )
            else:
                problem = "The tests lack completed evidence on a single engine revision. Rerun the suite."
        if candidate["suite_id"] != deployment["suite_id"]:
            raise HTTPException(404, "Test report unavailable.")
        if candidate["report_id"] == deployment["report_id"]:
            problem = "This report is already deployed."
        return candidate, problem

    def _evidence(self, flight: dict) -> None:
        """Newest attempt wins, including a held, incomplete or expired attempt.

        Never search the visible subset for a pass. A purge can leave a tombstone
        with no surviving runs, which must still shadow all earlier attempts.
        """
        candidate, rules = flight["candidate"], flight["rules"]
        required, age = rules["require_rehearsal"], rules["max_age_hours"]
        test = self.db.execute(
            """SELECT MIN(w.finished) AS oldest, MIN(w.catalog_revision) AS engine
            FROM studio_test_evidence e JOIN workflow_runs w ON w.id=e.run_id
            WHERE w.workspace=? AND e.report_id=?""",
            (self.scope, candidate["report_id"]),
        ).fetchone()
        latest = self.db.execute(
            """SELECT id FROM studio_rehearsals
            WHERE workspace=? AND endpoint=? AND candidate_id=?
            ORDER BY created DESC,rowid DESC LIMIT 1""",
            (self.scope, flight["endpoint"], candidate["workflow_id"]),
        ).fetchone()
        job = (
            self.db.execute(
                rehearsals._VISIBLE + " AND j.id=:id", {**self.ctx, "id": latest["id"]}
            ).fetchone()
            if latest
            else None
        )
        item = (
            rehearsals._render(self.db, self.settings, self.ctx, job, self.recent) if job else None
        )
        flight["rehearsal"] = item
        # Age actual executions. Regrading old tests leaves their execution
        # dates intact. Baseline traffic is subject only to retention.
        retention = self.settings.retention_days * 86400
        ttl = min(age * 3600, retention) if age else retention
        deadlines = {"test suite": test["oldest"] + ttl}
        issue = None
        passed = f"{_count(item['total'], 'replayed request')} passed." if item else ""
        if not item:
            if not required and not latest:
                issue = "No rehearsal required."
            elif candidate["workflow_id"] == flight["deployment"]["workflow_id"]:
                issue = "Choose a different saved workflow version to rehearse."
            elif latest:
                issue = "Latest rehearsal evidence expired or is unavailable. Rehearse again."
            else:
                issue = "Run a rehearsal against the current endpoint and health policy."
        else:
            runs = self.db.execute(
                """SELECT MIN(w.finished) AS oldest,
                    MIN(CASE WHEN t.side='candidate' THEN w.finished END) AS replay,
                    SUM(CASE WHEN t.side='candidate' AND w.catalog_revision<>? THEN 1 ELSE 0 END) AS changed
                FROM studio_rehearsal_runs t JOIN workflow_runs w ON w.id=t.run_id
                WHERE w.workspace=? AND t.rehearsal_id=?""",
                (test["engine"], self.scope, item["id"]),
            ).fetchone()
            if required and runs["oldest"] is not None:
                deadlines["rehearsal"] = runs["oldest"] + retention
                if runs["replay"] is not None:
                    deadlines["rehearsal"] = min(deadlines["rehearsal"], runs["replay"] + ttl)
            if item["revision"] != flight["deployment"]["revision"]:
                issue = "The endpoint revision changed. Rehearse against the current revision."
            elif item["stale"] or item["policy_version"] != flight["policy_version"]:
                issue = "The health policy changed. Rehearse against the current policy."
            elif item["verdict"] == "pending":
                issue = "Wait for the latest rehearsal to finish."
            elif item["status"] == "expired":
                issue = "Rehearsal evidence expired. Rehearse again."
            elif item["status"] == "cancelled":
                issue = "The latest rehearsal was cancelled. Run it again."
            elif runs["changed"]:
                issue = "The rehearsal ran on a different engine. Rehearse again."
            elif item["verdict"] != "pass":
                issue = "Latest rehearsal is on hold. Resolve the issues and rehearse again."
            elif item["total"] < rules["min_samples"]:
                issue = f"Latest rehearsal covered {_count(item['total'], 'request')}. Rehearse at least {rules['min_samples']}."
        flight["checks"].append(
            _check(
                "rehearsal",
                "Rehearsal",
                "optional" if not required else "hold" if issue else "pass",
                issue or passed,
            )
        )
        expired = [source for source, deadline in deadlines.items() if self.ctx["now"] >= deadline]
        flight["expires_at"] = min(deadlines.values())
        flight["checks"].append(
            _check(
                "freshness",
                "Evidence age",
                "hold" if expired else "pass" if age else "optional",
                f"Evidence has expired. Repeat the {' and '.join(expired)}."
                if expired
                else f"Retained runs are within the {age}-hour limit."
                if age
                else "Workspace retention applies.",
            )
        )

    def _review(self, row: sqlite3.Row, current: bool) -> dict:
        status = {"reject": "rejected", "withdraw": "withdrawn"}.get(row["decision"])
        if row["applied_revision"]:
            status = "applied"
        elif not status:
            status = (
                "stale"
                if not current or row["superseded"]
                else "approved"
                if row["decision"]
                else "pending"
            )
        own = self.person.user == row["requested_by"]
        fields = {k: row[k] for k in row.keys() if k not in {"binding", "workspace", "superseded"}}
        return {
            **self._public(fields),
            "status": status,
            "can_decide": status == "pending" and self.person.can("approver") and not own,
            "can_withdraw": status == "pending"
            and (self.person.can("admin") or (own and self.person.can("operator"))),
        }

    def _latest(self, endpoint: str, report_id: str) -> sqlite3.Row | None:
        return self.db.execute(
            """SELECT * FROM studio_launch_reviews WHERE workspace=? AND endpoint=? AND report_id=?
            ORDER BY requested_at DESC,rowid DESC LIMIT 1""",
            (self.scope, endpoint, report_id),
        ).fetchone()

    def preflight(
        self,
        endpoint: str,
        report_id: str,
        *,
        head: sqlite3.Row | None = None,
        candidate: dict | None = None,
    ) -> dict:
        if head is None:
            head = self._history(endpoint)[0]
        deployment = deployments._revision(head)
        problem = None
        if candidate is None:
            candidate, problem = self._inspect(deployment, report_id)
        rules = _rules(self.db, self.settings, self.scope, endpoint)[0]
        schedules = self.db.execute(
            """SELECT id,name,state FROM studio_schedules WHERE workspace=? AND endpoint=? AND revision=?
                AND state NOT IN ('stopped','completed') ORDER BY created DESC,id""",
            (self.scope, endpoint, deployment["revision"]),
        )
        flight = {
            "as_of": self.ctx["now"],
            "endpoint": endpoint,
            "deployment": self._public(deployment),
            "candidate": self._public(candidate),
            "rules": rules,
            "policy_version": _policies(self.db, self.scope, endpoint)[0]["version"],
            "schedules": [self._public(dict(row)) for row in schedules],
            "checks": [
                _check(
                    "tests",
                    "Test suite",
                    "hold" if problem else "pass",
                    problem or f"{_count(candidate['total'], 'case')} passed on the current suite.",
                )
            ],
        }
        self._evidence(flight)
        blocked = any(c["status"] == "hold" for c in flight["checks"])
        binding = _binding(flight)
        row = self._latest(endpoint, report_id)
        review = self._review(row, not blocked and row["binding"] == binding) if row else None
        status = review["status"] if review else None
        approval = rules["require_approval"]
        waiting = approval and status != "approved"
        if not approval:
            message = "Independent approval is optional."
        elif blocked:
            message = "Resolve the blocked checks before requesting approval."
        elif status == "approved":
            message = "An independent reviewer approved this launch."
        elif status == "pending":
            message = "Waiting for a different approver or administrator."
        elif status == "stale":
            message = "The evidence or rules changed. Request a fresh review."
        elif status in {"rejected", "withdrawn"}:
            message = f"The request was {status}. Read the decision before requesting a new review."
        else:
            message = "Request independent approval before promoting."
        flight["checks"].append(
            _check(
                "approval",
                "Independent approval",
                "optional" if not approval else "pending" if waiting else "pass",
                message,
            )
        )
        operator = self.person.can("operator")
        return {
            **flight,
            "review": review,
            "token": digest(
                [
                    self.scope,
                    binding,
                    review and review["id"],
                    status,
                    flight["checks"],
                    flight["schedules"],
                    flight["expires_at"],
                ]
            ),
            "verdict": "blocked" if blocked else "review" if waiting else "ready",
            "can_request": operator and not blocked and waiting and status != "pending",
            "can_promote": operator and not (blocked or waiting),
        }

    def overview(self, endpoint: str | None = None) -> dict:
        history = self._history(endpoint, _LIMIT + 1)
        heads = {r["name"]: r for r in (history[:1] if endpoint is not None else history)}
        candidates = deployments._candidates(self.db, self.blueprints, self.scope) if heads else []
        eligible = {c["report_id"]: c for c in candidates}
        targets = []
        for name, live in heads.items():
            deployment = deployments._revision(live)
            targets.append(
                {
                    "deployment": self._public(deployment),
                    "rules": _rules(self.db, self.settings, self.scope, name)[0],
                    "candidates": [
                        self._public(c)
                        for c in candidates
                        if c["suite_id"] == deployment["suite_id"]
                        and c["report_id"] != deployment["report_id"]
                    ],
                }
            )

        rows = self.db.execute(
            """SELECT * FROM studio_launch_reviews WHERE workspace=? AND (? IS NULL OR endpoint=?)
            AND allowed(workflow_id) ORDER BY requested_at DESC,rowid DESC LIMIT ?""",
            (self.scope, endpoint, endpoint, _LIMIT + 1),
        ).fetchall()
        reviews = []
        for row in rows[:_LIMIT]:
            head = heads.get(row["endpoint"])
            if not head:
                continue
            candidate = eligible.get(row["report_id"])
            if (
                candidate
                and not row["superseded"]
                and row["revision"] == head["revision"]
                and row["decision"] in (None, "approve")
            ):
                current = self.preflight(
                    row["endpoint"], row["report_id"], head=head, candidate=candidate
                )["review"]
                if current and current["id"] == row["id"]:
                    reviews.append(current)
                    continue
            reviews.append(self._review(row, False))
        if endpoint is None:
            return {"endpoints": targets, "reviews": reviews, "partial": len(rows) > _LIMIT}
        rules = _rules(self.db, self.settings, self.scope, endpoint, _LIMIT + 1)
        return {
            **targets[0],
            "reviews": reviews,
            "rules_history": rules[:_LIMIT],
            "history": [self._public(deployments._revision(h)) for h in history[:_LIMIT]],
            "partial": max(len(rows), len(history), len(rules)) > _LIMIT,
        }

    def change(
        self,
        endpoint: str,
        request: ChangeRules | RequestReview | DecideReview,
        review_id: str | None = None,
    ) -> dict:
        head = self._history(endpoint)[0]
        key = digest(request.request_key)
        signature = digest([self.person.user, endpoint, review_id, request.model_dump()])
        prior = self.db.execute(
            "SELECT * FROM studio_launch_commands WHERE workspace=? AND request_hash=?",
            (self.scope, key),
        ).fetchone()
        if prior and prior["signature"] != signature:
            raise RunConflict("This launch request key belongs to a different command.")
        if (
            not prior
            and isinstance(request, _Note)
            and self.settings.redact(request.note) != request.note
        ):
            raise HTTPException(422, "Remove sensitive values from the review note.")

        subject = f"{endpoint}@{head['revision']}"
        if isinstance(request, ChangeRules):
            if prior:
                return self._public(json.loads(prior["result"]))
            result = self._change_rules(endpoint, request)
            action = "rules"
        else:
            if prior:
                review_id = prior["result"]
            elif isinstance(request, RequestReview):
                review_id = self._request(endpoint, request)
            else:
                self._decide(endpoint, review_id, request)
            row = self.db.execute(
                "SELECT * FROM studio_launch_reviews WHERE workspace=? AND endpoint=? AND id=?",
                (self.scope, endpoint, review_id),
            ).fetchone()
            if not row or not self.settings.workflow_allowed(self.scope, row["workflow_id"]):
                raise HTTPException(404, "Review unavailable.")
            if prior:
                # Replays return the same object, with its current status and permissions.
                try:
                    current = self.preflight(endpoint, row["report_id"])["review"]
                except HTTPException as exc:
                    if exc.status_code != 404:
                        raise
                else:
                    if current and current["id"] == row["id"]:
                        return current
                return self._review(row, False)
            result = self._review(row, True)
            action = request.action if isinstance(request, DecideReview) else "request"
            subject += "/" + row["report_id"]

        self.db.execute(
            "INSERT INTO studio_launch_commands(workspace,request_hash,signature,result) VALUES (?,?,?,?)",
            (self.scope, key, signature, review_id or json.dumps(result)),
        )
        self.settings.audit(self.db, self.person, "launch." + action, subject)
        return result

    def _change_rules(self, endpoint: str, request: ChangeRules) -> dict:
        current = _rules(self.db, self.settings, self.scope, endpoint)[0]
        if request.base_version != current["version"]:
            raise RunConflict("Launch rules changed. Refresh before editing.")
        rules = request.model_dump(exclude={"request_key", "base_version"})
        if all(current[k] == v for k, v in rules.items()):
            raise RunConflict("These launch rules are already in effect.")
        self.db.execute(
            """INSERT INTO studio_launch_rules(workspace,endpoint,version,author,created,rules)
            VALUES (?,?,?,?,?,?)""",
            (
                self.scope,
                endpoint,
                request.base_version + 1,
                self.person.user,
                self.ctx["now"],
                json.dumps(rules),
            ),
        )
        return _rules(self.db, self.settings, self.scope, endpoint)[0]

    def _request(self, endpoint: str, request: RequestReview) -> str:
        flight = self.preflight(endpoint, request.report_id)
        if flight["token"] != request.token:
            raise RunConflict("Launch checks changed. Refresh before requesting approval.")
        if not flight["can_request"]:
            raise RunConflict("No review can be requested for this preflight.")
        candidate, rehearsal = flight["candidate"], flight["rehearsal"]
        review_id = uuid4().hex
        self.db.execute(_SUPERSEDE)
        self.db.execute(_REHEARSED)
        self.db.execute(
            """INSERT INTO studio_launch_reviews(
                id,workspace,endpoint,report_id,workflow_id,workflow_version,revision,rules_version,
                policy_version,rehearsal_id,binding,requested_by,requested_at,request_note)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                review_id,
                self.scope,
                endpoint,
                request.report_id,
                candidate["workflow_id"],
                candidate["workflow_version"],
                flight["deployment"]["revision"],
                flight["rules"]["version"],
                flight["policy_version"],
                rehearsal["id"] if rehearsal else None,
                _binding(flight),
                self.person.user,
                self.ctx["now"],
                request.note,
            ),
        )
        return review_id

    def _decide(self, endpoint: str, review_id: str | None, request: DecideReview) -> None:
        row = self.db.execute(
            "SELECT * FROM studio_launch_reviews WHERE workspace=? AND endpoint=? AND id=?",
            (self.scope, endpoint, review_id),
        ).fetchone()
        if not row or not self.settings.workflow_allowed(self.scope, row["workflow_id"]):
            raise HTTPException(404, "Review unavailable.")
        if request.action == "withdraw":
            if row["requested_by"] != self.person.user and not self.person.can("admin"):
                raise PermissionError(
                    "Only the requester or an administrator can withdraw a review."
                )
        elif row["requested_by"] == self.person.user:
            raise PermissionError("A different person must decide this review.")
        try:
            review = self.preflight(endpoint, row["report_id"])["review"]
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            review = None
        if not review or review["id"] != review_id or review["status"] != "pending":
            raise RunConflict("This review is stale or already decided. Refresh the preflight.")
        self.db.execute(
            """UPDATE studio_launch_reviews SET decision=?,decided_by=?,decided_at=?,decision_note=?
               WHERE workspace=? AND id=?""",
            (
                request.action,
                self.person.user,
                self.ctx["now"],
                request.note,
                self.scope,
                review_id,
            ),
        )

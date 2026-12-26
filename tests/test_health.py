"""Monitoring evaluates the same durable executions used by Studio deployments."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from aetheragents import health  # noqa: E402
from aetheragents.runstore import RunStore  # noqa: E402
from aetheragents.studio import create_studio_app  # noqa: E402
from aetheragents.workspace import Identity, StudioSettings  # noqa: E402
from runefleet.client import (  # noqa: E402
    EndpointHealth,
    FleetClient,
    HealthAction,
    HealthIndex,
    HealthPolicy,
    PolicyPreview,
)

API = "/studio/api"
DEPLOY = API + "/deployments/notes"
INDEX = API + "/health"
DETAIL = INDEX + "/notes"
POLICY = DETAIL + "/policy"
TRIAGE = DETAIL + "/triage"
OP = {"Authorization": "Bearer operator"}
ADMIN = {"Authorization": "Bearer admin"}
VIEWER = {"Authorization": "Bearer viewer"}
OTHER = {"Authorization": "Bearer other"}


@pytest.fixture
def settings(tmp_path):
    return StudioSettings(
        database=tmp_path / "health.db",
        identities={
            "operator": Identity(workspace="east", user="Lee", role="operator"),
            "admin": Identity(workspace="east", user="Alex", role="admin"),
            "viewer": Identity(workspace="east", user="Nova", role="viewer"),
            "other": Identity(workspace="west", user="Lee", role="operator"),
        },
        workflow_workspace="east",
        redactions=("private-input",),
    )


def post(client, path, data, status=201, headers=OP):
    r = client.post(path, json=data, headers=headers)
    assert r.status_code == status, r.text
    if r.is_success:
        assert r.headers["cache-control"] == "no-store"
    return r.json()


def submit(client, prompt, workflow_id=None):
    path = API + "/runs" if workflow_id else DEPLOY + "/runs"
    data = {"prompt": prompt, "request_key": uuid4().hex}
    if workflow_id:
        data["workflow_id"] = workflow_id
    run_id = post(client, path, data, 202)["id"]
    assert client.get(f"{API}/runs/{run_id}/events", headers=VIEWER).status_code == 200
    return run_id


@pytest.fixture
def client(settings):
    with TestClient(create_studio_app(settings=settings)) as http:
        # One intermediate node and two independent, nonempty final outputs.
        nodes = [
            {"id": "notes", "name": "Notes", "operation": "clean"},
            {"id": "actions", "name": "Actions", "operation": "checklist", "depends_on": ["notes"]},
            {"id": "stats", "name": "Stats", "operation": "stats", "depends_on": ["notes"]},
        ]
        flow = post(
            http,
            API + "/blueprints",
            {
                "definition": {"name": "Meeting notes", "nodes": nodes},
                "request_key": uuid4().hex,
            },
        )
        prompt = "Maya will review."
        suite = post(
            http,
            API + "/test-suites",
            {
                "name": "Meeting checks",
                "blueprint_id": flow["blueprint_id"],
                "cases": [
                    {
                        "name": "Owner",
                        "prompt": prompt,
                        "checks": [{"node": "notes", "kind": "contains", "value": "Maya"}],
                    }
                ],
            },
        )
        report = post(
            http,
            API + "/test-reports",
            {
                "workflow_id": flow["id"],
                "suite_id": suite["id"],
                "suite_version": 1,
                "run_ids": [submit(http, prompt, flow["id"])],
            },
        )
        post(
            http,
            DEPLOY,
            {
                "action": "promote",
                "request_key": uuid4().hex,
                "base_revision": 0,
                "report_id": report["id"],
            },
        )
        yield http


def detail(client):
    result = client.get(DETAIL, headers=VIEWER)
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    return EndpointHealth.model_validate_json(result.content)


def test_rechecks_existing_requests_across_revisions(client):
    empty = detail(client)
    assert empty.total == 0 and empty.health == "idle" and empty.pass_pct is None
    assert empty.policy.version == 0 and empty.policy.require_output
    first = submit(client, "Review the PILOT.")
    post(client, DEPLOY, {"action": "pause", "base_revision": 1, "request_key": uuid4().hex})
    assert detail(client).paused
    post(client, DEPLOY, {"action": "resume", "base_revision": 2, "request_key": uuid4().hex})
    second = submit(client, "Unpublished Draft")
    observed = detail(client)
    assert observed.health == "healthy" and observed.pass_pct == 100
    assert observed.revision == 3
    assert [r.id for r in observed.runs] == [second, first]
    assert [r.revision for r in observed.revisions] == [3, 1]
    assert observed.p95_ms == max(r.duration_ms for r in observed.runs)
    change = {"base_version": 0, "required_text": " pilot ", "forbidden_text": "DRAFT"}
    policy = HealthPolicy.model_validate(post(client, POLICY, change))
    assert policy.version == 1 and policy.author == "Lee" and policy.required_text == "pilot"
    post(client, POLICY, change, 409)
    post(client, POLICY, dict(change, base_version=1), 409)
    snapshot = detail(client)
    assert snapshot.health == "degraded" and snapshot.pass_pct == 50
    assert snapshot.revisions[0].breached == snapshot.revisions[1].passed == 1
    assert snapshot.last_run == snapshot.runs[0]
    assert snapshot.last_run.reasons == ["Required text missing", "Forbidden text found"]
    assert snapshot.incident.count == 1 and snapshot.incident.latest_run_id == second
    assert [p.version for p in snapshot.policies] == [1, 0]
    result = client.get(INDEX, headers=VIEWER)
    assert "Unpublished" not in result.text
    overview = HealthIndex.model_validate_json(result.content)
    assert overview.endpoints[0].incident == snapshot.incident
    assert overview.endpoints[0].recent_verdicts == snapshot.recent_verdicts == ["breach", "pass"]
    post(client, POLICY, {"base_version": 1})
    clear = detail(client)
    assert clear.total == 2 and clear.health == "healthy" and not clear.incident


def test_incident_snapshot_concurrency_and_audit(client, settings):
    post(client, POLICY, {"base_version": 0, "required_text": "pilot"})
    first = submit(client, "Review notes")
    original = detail(client).incident
    ack = {"token": original.token, "action": "acknowledge", "note": "Investigating."}
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda _: client.post(TRIAGE, json=ack, headers=OP), range(2)))
    assert sorted(r.status_code for r in replies) == [201, 409]
    seen = detail(client)
    assert seen.incident.acknowledged_by == "Lee" and seen.incident.status == "acknowledged"
    assert seen.history[0].latest_run_id == first
    post(client, TRIAGE, dict(ack, token=seen.incident.token), 409)
    resolve = {
        "token": seen.incident.token,
        "action": "resolve",
        "note": "Reviewed individual cases.",
    }
    second = submit(client, "More notes")
    post(client, TRIAGE, resolve, 409)
    current = detail(client).incident
    assert current.count == 2 and current.latest_run_id == second
    assert current.status == "acknowledged"
    submit(client, "Pilot complete")
    resolve["token"] = current.token
    post(client, TRIAGE, dict(resolve, note=" "), 422)
    event = HealthAction.model_validate(post(client, TRIAGE, resolve, headers=ADMIN))
    assert event.count == 2 and event.author == "Alex" and event.policy_version == 1
    post(client, TRIAGE, resolve, 409)
    with TestClient(create_studio_app(settings=settings)) as reopened:
        closed = detail(reopened)
        assert closed.health == "healthy" and closed.breached == 2
        assert closed.pass_pct == 33.33 and not closed.incident
        assert [r.triage for r in closed.runs] == [None, "resolved", "resolved"]
        assert [a.action for a in closed.history] == ["resolve", "acknowledge"]
        submit(reopened, "New issue")
        new = detail(reopened).incident
        assert new.count == 1 and new.status == "open"
        post(reopened, POLICY, {"base_version": 1, "required_text": "unseen"})
        post(reopened, TRIAGE, dict(resolve, token=new.token), 409)
        assert detail(reopened).incident.count == 4
    with settings.connect() as db:
        log = db.execute(
            "SELECT action,subject FROM studio_audit WHERE action LIKE 'health.%' ORDER BY id"
        )
        assert list(map(tuple, log)) == [
            ("health.policy", "notes@1"),
            ("health.acknowledge", "notes@1"),
            ("health.resolve", "notes@1"),
            ("health.policy", "notes@2"),
        ]


def test_boundaries_and_sensitive_data(client, settings, monkeypatch):
    assert client.get(INDEX).status_code == 401
    assert client.get(INDEX, headers=OTHER).json()["endpoints"] == []
    assert client.get(DETAIL, headers=OTHER).status_code == 404
    change = {"base_version": 0, "required_text": "[pilot].*"}
    for path, body in ((POLICY, change), (TRIAGE, {"action": "acknowledge", "token": "0" * 64})):
        post(client, path, body, 403, VIEWER)
        post(client, path, body, 404, OTHER)
        post(client, path, body, 403, {**ADMIN, "Origin": "https://example.invalid"})
    for invalid in (
        {"max_latency_ms": True},
        {"max_latency_ms": 86400001},
        {"max_cost_usd": 0},
        {"max_cost_usd": "0.5"},
        {"bad_key": "oops"},
        {"required_text": "x" * 161},
        {"required_text": "private-input"},
        {"forbidden_text": "secret=example"},
        {"required_text": "Pilot", "forbidden_text": "PIL"},
        {"base_version": -1},
    ):
        result = post(client, POLICY, {**change, **invalid}, 422)
        assert "private-input" not in str(result)
    post(client, POLICY, change)
    submit(client, "pilot")
    incident = detail(client).incident
    assert incident.reasons == ["Required text missing"]  # Literal, never a regex.
    for note in ("private-input", "x" * 501, "Bearer example"):
        post(client, TRIAGE, {"action": "acknowledge", "token": incident.token, "note": note}, 422)
    assert not detail(client).history
    post(client, TRIAGE, {"action": "acknowledge", "note": "Internal", "token": incident.token})
    settings.redactions = ("Internal", "pilot")
    redacted = detail(client)
    assert "Internal" not in redacted.model_dump_json()
    assert "pilot" not in redacted.model_dump_json()
    assert redacted.incident.count == 1
    with pytest.raises(ValueError):
        FleetClient().endpoint_health("notes/../other")
    monkeypatch.setattr(settings, "workflow_allowed", lambda scope, workflow_id: False)
    assert client.get(INDEX, headers=VIEWER).json()["endpoints"] == []
    assert client.get(DETAIL, headers=VIEWER).status_code == 404


def test_evidence_limits_and_leaf_checks(client, settings, monkeypatch):
    # Use recorded fields with fixed prices and elapsed time for exact threshold boundaries.
    run_id = submit(client, "Pilot")
    with settings.connect() as db:
        state = json.loads(
            db.execute("SELECT snapshot FROM workflow_runs WHERE id=?", (run_id,)).fetchone()[0]
        )
    nodes = state["nodes"]
    nodes["notes"]["output"] = "Hidden draft"
    nodes["stats"]["output"] = "   "
    nodes["notes"]["cost_usd"] = 0.0
    nodes["stats"]["cost_usd"] = 0.1
    nodes["actions"]["cost_usd"] = 0.2

    def save():
        with settings.connect() as db:
            db.execute(
                "UPDATE workflow_runs SET snapshot=?,created=finished-2 WHERE id=?",
                (json.dumps(state), run_id),
            )

    save()
    assert detail(client).incident.reasons == ["Empty final output"]
    rules = {
        "base_version": 0,
        "require_output": False,
        "required_text": "PILOT",
        "forbidden_text": "draft",
        "max_latency_ms": 2000,
        "max_cost_usd": 0.30,
    }
    draft = PolicyPreview.model_validate(post(client, DETAIL + "/preview", rules, 200, VIEWER))
    assert draft.cleared == 1 and draft.draft.passed == 1
    assert draft.runs[0].draft_verdict == "pass"
    post(client, POLICY, rules)
    result = detail(client)
    assert result.p95_ms == 2000 and result.last_run.cost_usd == 0.30 and result.passed == 1
    post(client, POLICY, dict(rules, base_version=1, max_latency_ms=1999, max_cost_usd=0.29))
    assert detail(client).incident.reasons == ["Latency limit exceeded", "Cost limit exceeded"]
    nodes["stats"]["cost_usd"] = None
    save()
    assert detail(client).incident.reasons == ["Latency limit exceeded", "Cost unavailable"]
    simulated = PolicyPreview.model_validate(
        post(client, DETAIL + "/preview", dict(rules, base_version=2), 200)
    )
    assert simulated.changed_reasons == 1
    assert simulated.runs[0].draft_reasons == ["Cost unavailable"]
    monkeypatch.setattr(health, "_SNAPSHOT_LIMIT", 10)
    assert detail(client).incident.reasons == ["Result too large to verify"]


def test_rolling_window_and_retention(client, settings, monkeypatch):
    monkeypatch.setattr(health, "_REQUESTS", 2)
    submit(client, "Older")
    submit(client, "Ignore cancellation")
    last = submit(client, "Latest")
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET status='cancelled'")
        db.execute("UPDATE workflow_runs SET status='failed' WHERE id=?", (last,))
    observed = detail(client)
    assert observed.partial and observed.total == 2 and observed.cancelled == 1
    assert observed.p95_ms is None and observed.pass_pct == 0
    assert observed.incident.reasons == ["Execution failed"]
    post(
        client,
        TRIAGE,
        {"action": "acknowledge", "token": observed.incident.token, "note": "Reviewing"},
    )
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET finished=1 WHERE id=?", (last,))
    expired = detail(client)
    assert not expired.history and not expired.partial and expired.health == "idle"
    assert expired.pass_pct is None and not expired.incident
    RunStore(settings).purge()
    with settings.connect() as db:
        for table in ("studio_health_decisions", "studio_health_events"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_scheduled_run_attribution(client):
    schedule = post(
        client,
        API + "/schedules",
        {
            "name": "Notes",
            "endpoint": "notes",
            "expected_revision": 1,
            "prompt": "Weekly notes",
            "request_key": uuid4().hex,
        },
    )
    deadline = time.monotonic() + 8
    while not (result := detail(client)).passed:
        assert time.monotonic() < deadline, result
        time.sleep(0.05)
    assert result.total == 1 and result.last_run.schedule_id == schedule["id"]
    assert result.last_run.schedule_number == 1


def test_limits_preserve_direct_endpoint_access(client, settings, monkeypatch):
    report = client.get(DEPLOY, headers=VIEWER).json()["deployment"]["report_id"]
    post(
        client,
        API + "/deployments/another",
        {
            "base_revision": 0,
            "action": "promote",
            "request_key": uuid4().hex,
            "report_id": report,
        },
    )
    monkeypatch.setattr(health, "_ENDPOINTS", 1)
    monkeypatch.setattr(health, "_HISTORY", 2)
    index = HealthIndex.model_validate_json(client.get(INDEX, headers=VIEWER).content)
    assert index.partial and [s.name for s in index.endpoints] == ["another"]
    for i in range(3):
        post(client, POLICY, {"base_version": i, "required_text": f"Review {i}"})
    run = submit(client, "In progress")
    # Simulate a lease held by another worker to inspect an active request.
    with settings.connect() as db:
        db.execute(
            "UPDATE workflow_runs SET status='running', finished=NULL, lease=? WHERE id=?",
            (time.time() + 120, run),
        )
    snapshot = detail(client)
    assert snapshot.health == "idle" and snapshot.active == 1
    assert not snapshot.incident and snapshot.pass_pct is None
    assert snapshot.recent_verdicts == ["active"]
    assert [p.version for p in snapshot.policies] == [3, 2]


def test_status_workspace_and_snapshot(client, settings, monkeypatch):
    post(client, POLICY, {"base_version": 0, "required_text": "policy-marker"})
    submit(client, "input-marker")
    incident = detail(client).incident
    post(
        client, TRIAGE, {"action": "acknowledge", "note": "triage-marker", "token": incident.token}
    )
    post(
        client,
        API + "/schedules",
        {
            "name": "Nightly review",
            "endpoint": "notes",
            "expected_revision": 1,
            "prompt": "schedule-marker",
            "start_at": time.time() + 3600,
            "request_key": uuid4().hex,
        },
    )
    for path in (API + "/status", API + "/status-report"):
        assert client.get(path).status_code == 401
        west = client.get(path, headers=OTHER)
        assert west.status_code == 200 and "Nightly review" not in west.text
        east = client.get(path, headers=VIEWER)
        assert east.status_code == 200 and east.headers["cache-control"] == "no-store"
        assert "Nightly review" in east.text
        assert all(
            s not in east.text
            for s in (
                "input-marker",
                "policy-marker",
                "triage-marker",
                "schedule-marker",
                incident.token,
            )
        )
        if path.endswith("-report"):
            assert list(east.json()) == ["html"]
        else:
            assert west.json()["endpoints"] == west.json()["schedules"] == []
            assert east.json()["unresolved"] == 1 and east.json()["blocked"] == 0
            assert east.json()["endpoints"][0]["name"] == "notes"

    # A concurrent change after the endpoint read appears only in the next report.
    read_schedules = health.schedule_index

    def pause_between_reads(db, settings, scope, now):
        settings.pause(settings.identities["admin"], True)
        return read_schedules(db, settings, scope, now)

    with monkeypatch.context() as mp:
        mp.setattr(health, "schedule_index", pause_between_reads)
        assert client.get(API + "/status", headers=VIEWER).json()["blocked"] == 0
    assert client.get(API + "/status", headers=VIEWER).json()["blocked"] == 1


def test_preview_draft_on_same_retained_requests_without_writes(client, settings):
    preview = DETAIL + "/preview"
    post(client, POLICY, {"base_version": 0, "required_text": "pilot"})
    new = submit(client, "Review PILOT notes.")
    cleared = submit(client, "Review renewal.")
    changed = submit(client, "Review draft.")
    same = submit(client, "Collect pilot feedback.")
    before = detail(client)
    post(client, TRIAGE, {"token": before.incident.token, "action": "acknowledge"})
    before = detail(client)
    proposal = {"base_version": 1, "forbidden_text": "Review"}
    with settings.connect() as db:
        count = db.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0]
    result = post(client, preview, proposal, 200, VIEWER)
    assert not result["partial"] and result["base_version"] == 1
    assert result["name"] == "notes" and result["revision"] == 1
    assert result["current"]["pass_pct"] == 50 and result["draft"]["pass_pct"] == 25
    assert result["new_breaches"] == 1 and result["cleared"] == 0 and result["changed_reasons"] == 2
    by_id = {r["id"]: r for r in result["runs"]}
    assert by_id[new]["change"] == "new_breach"
    assert by_id[same]["change"] == "unchanged"
    assert by_id[changed]["change"] == "changed_reasons"
    assert by_id[changed]["reasons"] == ["Required text missing"]
    assert by_id[changed]["draft_reasons"] == ["Forbidden text found"]
    assert by_id[changed]["triage"] == "acknowledged"
    assert "Review" not in str(result) and "feedback" not in str(result)
    second = post(client, preview, {"base_version": 1, "forbidden_text": "draft"}, 200, OP)
    assert second["cleared"] == 1
    assert next(r for r in second["runs"] if r["id"] == cleared)["change"] == "cleared"
    assert detail(client).model_dump(exclude={"as_of"}) == before.model_dump(exclude={"as_of"})
    with settings.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == count
        assert [
            r[0]
            for r in db.execute(
                "SELECT action FROM studio_audit WHERE action LIKE 'health.%' ORDER BY id"
            )
        ] == ["health.policy", "health.acknowledge"]

    post(client, POLICY, proposal)
    applied = detail(client)
    assert applied.policy.version == 2
    assert applied.incident.count == result["draft"]["breached"]
    assert applied.pass_pct == result["draft"]["pass_pct"]
    assert all(
        r.verdict == by_id[r.id]["draft_verdict"] and r.reasons == by_id[r.id]["draft_reasons"]
        for r in applied.runs
    )
    post(client, preview, proposal, 409, VIEWER)


def test_preview_boundaries_and_limited_history(client, settings, monkeypatch):
    preview = DETAIL + "/preview"
    body = {"base_version": 0, "required_text": "pilot"}
    post(client, preview, body, 401, {})
    post(client, preview, body, 404, OTHER)
    post(client, preview, body, 403, {**VIEWER, "Origin": "https://other.invalid"})
    for extra in (
        {"max_latency_ms": False},
        {"max_cost_usd": 0},
        {"required_text": "private-input"},
        {"forbidden_text": "secret=example"},
        {"forbidden_text": "PIL"},
    ):
        rejected = post(client, preview, {**body, **extra}, 422)
        assert "private-input" not in str(rejected)
    empty = post(client, preview, body, 200, VIEWER)
    assert not empty["runs"] and empty["draft"]["pass_pct"] is None
    ids = [submit(client, "Notes") for _ in range(4)]
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET status='failed' WHERE id=?", (ids[1],))
        db.execute("UPDATE workflow_runs SET status='cancelled' WHERE id=?", (ids[2],))
        db.execute(
            "UPDATE workflow_runs SET status='running', finished=NULL, lease=? WHERE id=?",
            (time.time() + 120, ids[3]),
        )
    monkeypatch.setattr(health, "_REQUESTS", 3)
    limited = post(client, preview, body, 200)
    assert limited["partial"] and limited["draft"] == limited["current"]
    assert [r["id"] for r in limited["runs"]] == ids[:0:-1]
    assert [r["draft_verdict"] for r in limited["runs"]] == ["active", "cancelled", "breach"]
    assert limited["runs"][-1]["draft_reasons"] == ["Execution failed"]
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET finished=1 WHERE id=?", (ids[1],))
    retained = post(client, preview, body, 200)
    assert not retained["partial"] and retained["new_breaches"] == 1
    assert retained["current"]["pass_pct"] == 100 and retained["draft"]["pass_pct"] == 0
    monkeypatch.setattr(settings, "workflow_allowed", lambda scope, workflow_id: False)
    post(client, preview, body, 404, VIEWER)

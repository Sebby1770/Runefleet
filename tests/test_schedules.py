"""The schedule clock admits real deployment runs through the durable workspace queue."""

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from aetheragents import schedules  # noqa: E402
from aetheragents.blueprint_api import BlueprintStore  # noqa: E402
from aetheragents.runstore import RunStore  # noqa: E402
from aetheragents.studio import create_studio_app  # noqa: E402
from aetheragents.workspace import Identity, StudioSettings  # noqa: E402

API = "/studio/api/"
BASE = API + "schedules"
DEPLOY = API + "deployments/digest"
OPERATOR = Identity(workspace="north", user="Maya", role="operator")
OWNER = Identity(workspace="north", user="Lee", role="admin")
OP = {"Authorization": "Bearer editor"}
ADMIN = {"Authorization": "Bearer owner"}
VIEW = {"Authorization": "Bearer observer"}
OTHER = {"Authorization": "Bearer other"}


@pytest.fixture
def settings(tmp_path):
    return StudioSettings(
        database=tmp_path / "app.db",
        identities={
            "editor": OPERATOR,
            "owner": OWNER,
            "observer": Identity(workspace="north", user="Luca", role="viewer"),
            "other": Identity(workspace="south", user="Maya", role="operator"),
        },
        workflow_workspace="north",
        redactions=("sensitive-value",),
    )


def post(client, path, data, status=201, headers=OP):
    r = client.post(path, json=data, headers=headers)
    assert r.status_code == status, r.text
    if r.is_success:
        assert r.headers["cache-control"] == "no-store"
    return r.json()


def publish(client, *, profile=False):
    node = {"id": "tasks", "name": "Actions", "operation": "checklist"}
    if profile:
        node.update(operation="agent", profile_id="action-items", profile_revision="v1")
    flow = post(
        client,
        API + "blueprints",
        {
            "request_key": uuid4().hex,
            "definition": {
                "name": "Team notes",
                "nodes": [node],
            },
        },
    )
    suite = post(
        client,
        API + "test-suites",
        {
            "blueprint_id": flow["blueprint_id"],
            "name": "Checks",
            "cases": [
                {
                    "name": "Checklist",
                    "prompt": "Review notes",
                    "checks": [{"kind": "nonempty", "node": "tasks"}],
                }
            ],
        },
    )
    run = post(
        client,
        API + "runs",
        {"workflow_id": flow["id"], "prompt": "Review notes", "request_key": uuid4().hex},
        202,
    )
    assert client.get(API + "runs/" + run["id"] + "/events", headers=VIEW).status_code == 200
    report = post(
        client,
        API + "test-reports",
        {
            "workflow_id": flow["id"],
            "suite_id": suite["id"],
            "suite_version": 1,
            "run_ids": [run["id"]],
        },
    )
    return post(
        client,
        DEPLOY,
        {
            "action": "promote",
            "report_id": report["id"],
            "request_key": uuid4().hex,
            "base_revision": 0,
        },
    )


@pytest.fixture
def client(settings):
    with TestClient(create_studio_app(settings=settings)) as http:
        publish(http)
        yield http


def request(**kw):
    return {
        "name": "Weekly review",
        "prompt": "Review notes. Review notes.",
        "endpoint": "digest",
        "expected_revision": 1,
        "request_key": uuid4().hex,
        **kw,
    }


def change(item, action, **kw):
    return {"base_version": item["version"], "action": action, "request_key": uuid4().hex, **kw}


def get(client, path):
    r = client.get(path, headers=VIEW)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def wait_for(client, path, count=1, status="completed"):
    until = time.monotonic() + 10
    while time.monotonic() < until:
        detail = get(client, path)
        if detail["dispatched"] == count and detail["occurrences"][0]["status"] == status:
            return detail
        time.sleep(0.05)
    pytest.fail(f"Waiting for the timer at {path}")


def test_real_timer_once_and_repeated_request(client, settings):
    body = request(start_at=time.time() + 0.1)
    created = post(client, BASE, body)
    assert not created["occurrences"]
    path = BASE + "/" + created["id"]
    detail = wait_for(client, path)
    assert detail["status"] == "completed" and detail["dispatched"] == 1
    assert not detail["preview"] and detail["next_at"] is None
    occurrence = detail["occurrences"][0]
    assert occurrence["dispatched_at"] >= body["start_at"] == occurrence["scheduled_at"]
    assert occurrence["number"] == 1 and occurrence["skipped"] == 0
    run_id = occurrence["run_id"]
    run = get(client, API + "runs/" + run_id)
    assert run["actor"] == "Maya" and run["nodes"]["tasks"]["output"] == "- [ ] Review notes."
    assert get(client, DEPLOY)["runs"][0]["id"] == run_id
    assert post(client, BASE, body) == detail
    post(client, BASE, {**body, "prompt": "A different task"}, 409)
    post(client, path, change(detail, "resume"), 409)
    with settings.connect() as db:
        actions = [r[0] for r in db.execute("SELECT action FROM studio_audit")]
        assert actions.count("schedule.dispatched") == actions.count("deployment.run") == 1
    assert client.delete(API + "runs/" + run_id, headers=ADMIN).status_code == 200
    expired = post(client, BASE, body)["occurrences"][0]
    assert expired["run_id"] is None and expired["status"] == "expired"
    assert get(client, DEPLOY)["runs"] == []


def test_preview_is_read_only_and_scope_isolation(client):
    data = request(start_at=time.time() + 120, interval_seconds=90, max_runs=9)
    plan = data.copy()
    del plan["request_key"]
    preview = post(client, BASE + "/preview", plan, 200)
    assert preview["preview"] == [data["start_at"] + n * 90 for n in range(5)]
    assert preview["workflow_version"] == 1 and not preview["requires_agents"]
    assert get(client, BASE)["schedules"] == []
    assert client.get(BASE).status_code == 401
    for headers in [VIEW, {"Origin": "https://other.example", **OP}]:
        post(client, BASE, data, 403, headers)
    post(client, BASE, data, 404, OTHER)
    created = post(client, BASE, data)
    path = BASE + "/" + created["id"]
    assert get(client, BASE)["schedules"][0]["id"] == created["id"]
    assert "prompt" not in get(client, BASE)["schedules"][0]
    assert client.get(BASE, headers=OTHER).json()["schedules"] == []
    assert client.get(path, headers=OTHER).status_code == 404
    post(client, path, change(created, "pause"), 404, OTHER)
    post(client, path, change(created, "stop"), 403, VIEW)
    for kw in [
        {"name": " "},
        {"prompt": "   "},
        {"name": "sensitive-value"},
        {"prompt": "password=abc"},
        {"interval_seconds": 59, "max_runs": 2},
        {"interval_seconds": 60, "max_runs": 1},
        {"interval_seconds": 60, "max_runs": 101},
        {"max_runs": 2},
        {"max_runs": True},
        {"start_at": 0},
        {"start_at": time.time() + 366 * 86400},
        {"start_at": False},
        {"expected_revision": 0},
        {"request_key": " invalid "},
        {"endpoint": "../private"},
    ]:
        post(client, BASE, request(**kw), 422)
    post(client, BASE, request(expected_revision=42), 409)


def test_pause_rebind_after_revision_changes_and_stop(client):
    data = request(start_at=time.time() + 3600, interval_seconds=60, max_runs=2)
    item = post(client, BASE, data)
    path = BASE + "/" + item["id"]
    post(client, DEPLOY, {"action": "pause", "base_revision": 1, "request_key": "halt"})
    blocked = get(client, path)
    assert blocked["status"] == "blocked" and blocked["requires_rebind"]
    post(client, path, change(blocked, "rebind", expected_revision=2), 409)
    post(client, DEPLOY, {"action": "resume", "base_revision": 2, "request_key": "allow"})
    assert get(client, path)["requires_rebind"]
    command = change(item, "pause")
    paused = post(client, path, command, 200)
    assert paused["status"] == "paused" and paused["version"] == 2
    assert post(client, path, command, 200) == paused
    post(client, path, change(item, "stop"), 409)
    post(client, path, change(paused, "resume"), 409)
    post(client, path, change(paused, "rebind"), 422)
    post(client, path, change(paused, "rebind", expected_revision=1), 409)
    bound = post(client, path, change(paused, "rebind", expected_revision=3), 200, ADMIN)
    assert bound["revision"] == 3 and bound["status"] == "paused" and bound["owner"] == "Lee"
    resumed = post(client, path, change(bound, "resume"), 200)
    assert resumed["status"] == "scheduled" and resumed["version"] == 4
    stopped = post(client, path, change(resumed, "stop"), 200)
    assert stopped["status"] == "stopped" and stopped["next_at"] is None
    post(client, path, change(stopped, "resume"), 409)
    assert not get(client, DEPLOY)["runs"]


def test_restart_coalesces_missed_slots_without_catchup(settings, monkeypatch):
    start = time.time() + 600
    data = request(start_at=start, interval_seconds=60, max_runs=2)
    with TestClient(create_studio_app(settings=settings)) as client:
        publish(client)
        item = post(client, BASE, data)
    path = BASE + "/" + item["id"]
    clock = [start + 125]
    monkeypatch.setattr(schedules, "time", SimpleNamespace(time=lambda: clock[0]))
    with TestClient(create_studio_app(settings=settings)) as client:
        first = wait_for(client, path)
        assert first["skipped"] == 2 and first["next_at"] == start + 180
        assert first["occurrences"][0]["scheduled_at"] == start + 120
        assert post(client, BASE, data)["id"] == item["id"]
        paused = post(client, path, change(first, "pause"), 200)
        clock[0] = start + 251
        schedules.ScheduleStore(RunStore(settings), BlueprintStore(settings)).tick()
        assert get(client, path)["dispatched"] == 1
        post(client, path, change(paused, "resume"), 200)
        final = wait_for(client, path, 2)
        assert final["status"] == "completed" and final["skipped"] == 3
        assert [r["scheduled_at"] for r in final["occurrences"]] == [start + 240, start + 120]
        assert len(get(client, DEPLOY)["runs"]) == 2


def test_concurrent_dispatch_and_rollback_on_storage_failure(settings, monkeypatch):
    start = time.time() + 600
    with TestClient(create_studio_app(settings=settings)) as client:
        publish(client)
        data = request(start_at=start, interval_seconds=60, max_runs=3)
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: post(client, BASE, data), range(4)))
        assert len({r["id"] for r in responses}) == 1
    clock = [start + 1]
    monkeypatch.setattr(schedules, "time", SimpleNamespace(time=lambda: clock[0]))
    timer = schedules.ScheduleStore(RunStore(settings), BlueprintStore(settings))
    with settings.connect() as db:
        db.execute(
            "CREATE TRIGGER partial BEFORE INSERT ON studio_schedule_runs "
            "BEGIN SELECT RAISE(ABORT, 'partial'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        timer.tick()
    with settings.connect() as db:
        assert db.execute("SELECT count(*) FROM studio_deployment_runs").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM workflow_runs").fetchone()[0] == 1
        db.execute("DROP TRIGGER partial")
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda _: timer.tick(), range(5)))
    clock[0] = start + 120
    timer.tick()
    with settings.connect() as db:
        assert db.execute("SELECT count(*) FROM studio_schedule_runs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM studio_deployment_runs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM workflow_runs").fetchone()[0] == 2
        assert "previous run" in db.execute("SELECT deferred FROM studio_schedules").fetchone()[0]


def test_revocation_admission_pause_queue_and_rebind(settings, monkeypatch):
    start = time.time() + 60
    with TestClient(create_studio_app(settings=settings)) as client:
        publish(client)
        item = post(client, BASE, request(start_at=start))
    timer = schedules.ScheduleStore(RunStore(settings), BlueprintStore(settings))
    clock = [start]
    monkeypatch.setattr(schedules, "time", SimpleNamespace(time=lambda: clock[0]))
    path = BASE + "/" + item["id"]
    del settings.identities["editor"]
    timer.tick()
    # Without ASGI lifespan, all scheduling is driven explicitly by these ticks.
    client = TestClient(create_studio_app(settings=settings))
    blocked = get(client, path)
    assert blocked["status"] == "blocked" and "operator" in blocked["reason"]
    assert get(client, DEPLOY)["runs"] == []
    bound = post(client, path, change(item, "rebind", expected_revision=1), 200, ADMIN)
    assert bound["owner"] == "Lee"
    settings.pause(OWNER, True)
    timer.tick()
    assert get(client, path)["dispatched"] == 0 and "paused" in get(client, path)["reason"]
    settings.pause(OWNER, False)
    clock[0] += 4
    settings.max_active = 1
    store = RunStore(settings)
    entry = BlueprintStore(settings).resolve("north", bound["workflow_id"])[0]
    for i in range(8):
        store.create(OWNER, entry, "Unrelated", str(i))
    timer.tick()
    blocked = get(client, path)
    assert blocked["dispatched"] == 0 and "queue is full" in blocked["reason"]
    store.cancel(OWNER, store.recent("north", 1)[0]["id"])
    clock[0] += 4
    timer.tick()
    assert get(client, path)["dispatched"] == 1
    assert store.recent("north", 1)[0]["actor"] == "Lee"
    client.close()


def test_changed_endpoint_requires_explicit_rebind_before_due_dispatch(settings, monkeypatch):
    start = time.time() + 300
    with TestClient(create_studio_app(settings=settings)) as client:
        publish(client)
        item = post(client, BASE, request(start_at=start))
        post(client, DEPLOY, {"action": "pause", "base_revision": 1, "request_key": "pause"})
        post(client, DEPLOY, {"action": "resume", "base_revision": 2, "request_key": "resume"})
    path = BASE + "/" + item["id"]
    monkeypatch.setattr(schedules, "time", SimpleNamespace(time=lambda: start))
    schedules.ScheduleStore(RunStore(settings), BlueprintStore(settings)).tick()
    with TestClient(create_studio_app(settings=settings)) as client:
        assert get(client, path)["requires_rebind"] and not get(client, DEPLOY)["runs"]
        post(client, path, change(item, "rebind", expected_revision=3), 200)
        final = wait_for(client, path)
        assert final["occurrences"][0]["revision"] == 3


def test_missing_profile_defers_and_budget_rejection_counts_once(settings, monkeypatch):
    profile = Path(__file__).resolve().parents[1] / "examples" / "studio_agents.py"
    start = time.time() + 300
    with TestClient(create_studio_app(settings=settings, agent_file=profile)) as client:
        publish(client, profile=True)
        item = post(client, BASE, request(start_at=start))
    assert item["requires_agents"]
    path = BASE + "/" + item["id"]
    clock = [start]
    monkeypatch.setattr(schedules, "time", SimpleNamespace(time=lambda: clock[0]))
    schedules.ScheduleStore(RunStore(settings), BlueprintStore(settings)).tick()
    with TestClient(create_studio_app(settings=settings)) as client:
        assert "agents" in get(client, path)["reason"]
        assert get(client, DEPLOY)["runs"] == []
    settings.max_cost_usd = 0.0
    clock[0] += 4
    with TestClient(create_studio_app(settings=settings, agent_file=profile)) as client:
        detail = wait_for(client, path, status="failed")
        assert detail["status"] == "completed" and detail["dispatched"] == 1
        run = get(client, API + "runs/" + detail["occurrences"][0]["run_id"])
        assert "priced model" in run["error"] or "Cost allowance" in run["error"]


def test_request_only_identity_prevents_unattended_admission(settings, monkeypatch):
    start = time.time() + 300
    with TestClient(create_studio_app(settings=settings)) as client:
        publish(client)
        item = post(client, BASE, request(start_at=start))
    path = BASE + "/" + item["id"]
    settings.identities = None
    settings.identity_resolver = lambda _: OPERATOR
    monkeypatch.setattr(schedules, "time", SimpleNamespace(time=lambda: start))
    schedules.ScheduleStore(RunStore(settings), BlueprintStore(settings)).tick()
    with TestClient(create_studio_app(settings=settings)) as client:
        assert not get(client, BASE)["enabled"] and get(client, path)["requires_rebind"]
        assert not get(client, path)["enabled"]
        assert "identity provider" in get(client, path)["reason"]
        post(client, BASE, request(), 403)
        post(client, path, change(item, "rebind", expected_revision=1), 403)
        post(client, path, change(item, "stop"), 200)
        assert not get(client, DEPLOY)["runs"]

"""Studio deployment contracts against actual Builder runs and reports."""

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from aetheragents.studio import create_studio_app  # noqa: E402
from aetheragents.workspace import Identity, StudioSettings  # noqa: E402

API = "/studio/api"
LIST = API + "/deployments"
ENDPOINT = LIST + "/meeting-notes"
RUNS = ENDPOINT + "/runs"
OP = {"Authorization": "Bearer editor"}
READ = {"Authorization": "Bearer observer"}
ADMIN = {"Authorization": "Bearer owner"}
WEST = {"Authorization": "Bearer other"}


@pytest.fixture
def settings(tmp_path):
    return StudioSettings(
        database=tmp_path / "releases.db",
        identities={
            "editor": Identity(workspace="east", user="Lee", role="operator"),
            "observer": Identity(workspace="east", user="Nova", role="viewer"),
            "owner": Identity(workspace="east", user="Sky", role="admin"),
            "other": Identity(workspace="west", user="Lee", role="admin"),
        },
        workflow_workspace="east",
        redactions=("private-input",),
    )


@pytest.fixture
def client(settings):
    with TestClient(create_studio_app(settings=settings)) as http:
        yield http


def _post(client, path, body, status=201, headers=OP):
    response = client.post(path, json=body, headers=headers)
    assert response.status_code == status, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def _publish(client, prior=None, profile=False):
    node = {"id": "tasks", "name": "Actions", "operation": "clean"}
    body = {"definition": {"name": "Notes", "nodes": [node]}, "request_key": uuid4().hex}
    if profile:
        node.update(operation="agent", profile_id="action-items", profile_revision="v1")
    if prior:
        body.update(blueprint_id=prior["blueprint_id"], base_version=prior["version"])
        node.update(operation="checklist")
    return _post(client, API + "/blueprints", body)


def _suite(client, blueprint, prior=None):
    spec = {
        "name": "Notes checks",
        "blueprint_id": blueprint["blueprint_id"],
        "cases": [
            {
                "name": "Owner",
                "prompt": "Maya will draft a summary.",
                "checks": [{"node": "tasks", "kind": "contains", "value": "Maya"}],
            }
        ],
    }
    if prior:
        spec.update(suite_id=prior["id"], base_version=prior["version"])
    return _post(client, API + "/test-suites", spec)


def _wait(client, run):
    path = API + "/runs/" + run["id"]
    assert client.get(path + "/events", headers=READ).status_code == 200
    return client.get(path, headers=READ).json()


def _report(client, blueprint, suite):
    result = _post(
        client,
        API + "/runs",
        {
            "workflow_id": blueprint["id"],
            "prompt": suite["cases"][0]["prompt"],
            "request_key": uuid4().hex,
        },
        202,
    )
    _wait(client, result)
    return _post(
        client,
        API + "/test-reports",
        {
            "suite_id": suite["id"],
            "suite_version": suite["version"],
            "workflow_id": blueprint["id"],
            "run_ids": [result["id"]],
        },
    )


def _change(base, action="promote", **target):
    return {"action": action, "base_revision": base, "request_key": uuid4().hex, **target}


def _initial(client):
    bp = _publish(client)
    suite = _suite(client, bp)
    report = _report(client, bp, suite)
    return bp, suite, report


def test_promote_new_version_rollback_and_pause(client, settings):
    bp, suite, report = _initial(client)
    candidates = client.get(LIST, headers=READ).json()["candidates"]
    assert candidates == [
        {
            "workflow_id": bp["id"],
            "workflow_name": "Notes",
            "workflow_version": 1,
            "blueprint_id": bp["blueprint_id"],
            "requires_agents": False,
            "suite_id": suite["id"],
            "suite_version": 1,
            "suite_name": "Notes checks",
            "report_id": report["id"],
            "tested_at": report["created"],
            "passed": 1,
            "total": 1,
            "checks_passed": 1,
            "checks_total": 1,
        }
    ]
    command = _change(0, report_id=report["id"])
    first = _post(client, ENDPOINT, command)
    assert first["revision"] == 1 and first["author"] == "Lee"
    assert first["report_available"] and not first["paused"]
    assert _post(client, ENDPOINT, command) == first
    assert client.post(ENDPOINT, headers=ADMIN, json=command).status_code == 409

    # Publishing alone must leave the stable endpoint on the old version.
    edited = _publish(client, bp)
    body = {"prompt": "Send private-input.", "request_key": "sample", "expected_revision": 1}
    run = _post(client, RUNS, body, 202)
    assert run["deployment_revision"] == 1 and run["deployment"] == first["name"]
    assert run["workflow_id"] == bp["id"]
    assert _wait(client, run)["nodes"]["tasks"]["output"] == "Send [redacted]."
    new = _report(client, edited, suite)
    promoted = _post(client, ENDPOINT, _change(1, report_id=new["id"]))
    assert promoted["workflow_id"] == edited["id"]
    again = _post(client, RUNS, body, 202)
    assert again["id"] == run["id"] and again["deployment_revision"] == 1
    assert client.post(RUNS, headers=OP, json=dict(body, prompt="Different")).status_code == 409
    assert client.post(RUNS, headers=ADMIN, json=body).status_code == 409
    guarded = dict(body, request_key="new")
    assert client.post(RUNS, headers=OP, json=guarded).status_code == 409
    second = _post(client, RUNS, dict(guarded, expected_revision=2), 202)
    assert second["deployment_revision"] == 2
    assert _wait(client, second)["nodes"]["tasks"]["output"] == "- [ ] Send [redacted]."

    paused = _post(client, ENDPOINT, _change(2, "pause"))
    assert paused["paused"]
    assert client.post(RUNS, headers=OP, json=dict(body, request_key="pause")).status_code == 409
    assert _post(client, RUNS, body, 202)["id"] == run["id"]
    reverted = _post(client, ENDPOINT, _change(3, "rollback", target_revision=1))
    assert reverted["workflow_id"] == bp["id"] and reverted["paused"]
    assert reverted["target_revision"] == 1
    resumed = _post(client, ENDPOINT, _change(4, "resume"))
    assert not resumed["paused"]
    assert _post(client, ENDPOINT, command) == first
    assert client.get(LIST, headers=READ).json()["deployments"] == [resumed]
    detail = client.get(ENDPOINT, headers=READ).json()
    assert detail["history"] == [resumed, reverted, paused, promoted, first]
    assert detail["deployment"] == resumed
    assert [r["id"] for r in detail["runs"]] == [second["id"], run["id"]]
    assert detail["runs"][1] == {
        "id": run["id"],
        "revision": 1,
        "started": run["started"],
        "workflow_id": bp["id"],
        "workflow_name": "Notes",
        "status": "completed",
    }
    with settings.connect() as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM studio_audit WHERE action LIKE 'deployment.%'"
            ).fetchone()[0]
            == 7
        )
        assert "private-input" not in str(list(db.iterdump()))


def test_only_latest_passing_report_of_current_suite_is_eligible(client, settings):
    bp, suite, old = _initial(client)
    settings.max_tokens = 1
    failed = _report(client, bp, suite)
    assert failed["failed"] == 1
    assert client.get(LIST, headers=READ).json()["candidates"] == []
    settings.max_tokens = None
    for key in (old["id"], failed["id"], uuid4().hex):
        assert client.post(ENDPOINT, headers=OP, json=_change(0, report_id=key)).status_code == 409
    current = _report(client, bp, suite)
    revised = _suite(client, bp, suite)
    assert client.get(LIST, headers=READ).json()["candidates"] == []
    stale = _change(0, report_id=current["id"])
    assert client.post(ENDPOINT, headers=OP, json=stale).status_code == 409
    passing = _report(client, bp, revised)
    _post(client, ENDPOINT, _change(0, report_id=passing["id"]))
    other = _report(client, bp, _suite(client, bp))
    assert (
        client.post(ENDPOINT, headers=OP, json=_change(1, report_id=other["id"])).status_code == 409
    )


def test_concurrency_and_atomic_admission(client, settings):
    _, _, report = _initial(client)
    with ThreadPoolExecutor(max_workers=4) as pool:

        def promote(_):
            return client.post(ENDPOINT, headers=OP, json=_change(0, report_id=report["id"]))

        replies = list(pool.map(promote, range(4)))
        assert sorted(r.status_code for r in replies) == [201, 409, 409, 409]
        body = {"prompt": "Run once", "request_key": "one"}
        settings.pause(settings.identities["owner"], True)
        assert client.post(RUNS, headers=OP, json=body).status_code == 403
        settings.pause(settings.identities["owner"], False)
        results = list(pool.map(lambda _: _post(client, RUNS, body, 202), range(4)))
        assert len({result["id"] for result in results}) == 1
        _wait(client, results[0])
    assert len(client.get(ENDPOINT, headers=READ).json()["runs"]) == 1


def test_roles_redactions_and_cross_workspace_isolation(client):
    _, _, report = _initial(client)
    create = _change(0, report_id=report["id"])
    assert client.get(LIST).status_code == 401
    assert client.post(ENDPOINT, headers=READ, json=create).status_code == 403
    assert client.post(ENDPOINT, headers=WEST, json=create).status_code == 409
    assert (
        client.post(
            ENDPOINT, headers={**OP, "Origin": "https://other.example"}, json=create
        ).status_code
        == 403
    )
    secret = client.post(LIST + "/private-input", headers=OP, json=create)
    assert secret.status_code == 422 and "private-input" not in secret.text
    _post(client, ENDPOINT, create, headers=ADMIN)
    assert client.get(LIST, headers=WEST).json() == {"deployments": [], "candidates": []}
    assert client.get(ENDPOINT, headers=WEST).status_code == 404
    body = {"request_key": "example", "prompt": "restricted"}
    assert client.post(RUNS, headers=READ, json=body).status_code == 403
    assert client.post(RUNS, headers=WEST, json=body).status_code == 404
    assert client.post(ENDPOINT, headers=WEST, json=_change(1, "pause")).status_code == 404


def test_only_legal_transitions_and_exact_versions(client):
    _, _, report = _initial(client)
    create = _change(0, report_id=report["id"])
    for invalid in ("UPPER", "a--b", "1test", "-oops", "abc-", "long" * 13):
        assert client.post(LIST + "/" + invalid, headers=OP, json=create).status_code == 422
    for bad in (
        _change(0),
        _change(0, "rollback"),
        _change(0, "resume", target_revision=1),
        dict(create, passed=True),
        dict(create, request_key=" "),
        dict(create, base_revision=False),
    ):
        assert client.post(ENDPOINT, headers=OP, json=bad).status_code == 422
    _post(client, ENDPOINT, create)
    for bad in (
        _change(1, report_id=report["id"]),
        _change(0, "pause"),
        _change(1, "resume"),
        _change(1, "rollback", target_revision=1),
        _change(1, "rollback", target_revision=9),
        dict(create, base_revision=1, action="pause", report_id=None),
    ):
        assert client.post(ENDPOINT, headers=OP, json=bad).status_code == 409
    body = {"prompt": "ok", "request_key": "key"}
    for bad in (
        dict(body, prompt=" "),
        dict(body, workflow_id="override"),
        dict(body, expected_revision=True),
        dict(body, request_key=""),
    ):
        assert client.post(RUNS, headers=OP, json=bad).status_code == 422


@pytest.mark.parametrize("purge", [False, True])
def test_report_expiry_and_run_tombstone(client, settings, purge):
    _, _, report = _initial(client)
    create = _change(0, report_id=report["id"])
    _post(client, ENDPOINT, create)
    body = {"prompt": "Send once", "request_key": "retry"}
    run = _post(client, RUNS, body, 202)
    _wait(client, run)
    if purge:
        with settings.connect() as db:
            db.execute("UPDATE workflow_runs SET finished=?", (time.time() - 86400 * 40,))
    else:
        for run_id in (run["id"], report["cases"][0]["run_id"]):
            assert client.delete(API + "/runs/" + run_id, headers=ADMIN).status_code == 200
    detail = client.get(ENDPOINT, headers=READ).json()
    assert not detail["deployment"]["report_available"] and not detail["runs"]
    assert client.get(LIST, headers=READ).json()["candidates"] == []
    assert client.post(LIST + "/other", headers=OP, json=create).status_code == 409
    assert client.post(RUNS, headers=OP, json=body).status_code == 410
    new = _post(client, RUNS, dict(body, request_key="another"), 202)
    assert _wait(client, new)["status"] == "completed"


def test_new_engine_requires_new_test_evidence(client, monkeypatch):
    _, _, report = _initial(client)
    _post(client, ENDPOINT, _change(0, report_id=report["id"]))
    monkeypatch.setattr("aetheragents.blueprint_api.ENGINE_REVISION", "future")
    body = {"request_key": "test", "prompt": "Hello"}
    assert client.post(RUNS, headers=OP, json=body).status_code == 409
    assert client.get(LIST, headers=READ).json()["candidates"] == []


def test_removed_profile_blocks_fresh_runs_but_retries_survive_restart(settings):
    example = Path(__file__).resolve().parents[1] / "examples" / "studio_agents.py"
    body = {"request_key": "first", "prompt": "Maya will write the spec."}
    with TestClient(create_studio_app(settings=settings, agent_file=example)) as client:
        bp = _publish(client, profile=True)
        report = _report(client, bp, _suite(client, bp))
        entry = _post(client, ENDPOINT, _change(0, report_id=report["id"]))
        assert entry["requires_agents"]
        run = _post(client, RUNS, body, 202)
        assert _wait(client, run)["status"] == "completed"
    with TestClient(create_studio_app(settings=settings)) as client:
        assert _post(client, RUNS, body, 202)["id"] == run["id"]
        assert client.post(RUNS, headers=OP, json=dict(body, request_key="next")).status_code == 409
        assert client.get(LIST, headers=READ).json()["candidates"] == []
        assert _post(client, ENDPOINT, _change(1, "pause"))["paused"]
        assert client.post(ENDPOINT, headers=OP, json=_change(2, "resume")).status_code == 409

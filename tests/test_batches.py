"""Batch admission is atomic and each output belongs to one durable, versioned run."""

import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from aetheragents.runstore import RunStore
from aetheragents.studio import create_studio_app
from aetheragents.workspace import Identity, StudioSettings

BATCHES = "/studio/api/batches"
RUNS = "/studio/api/runs"
BLUEPRINTS = "/studio/api/blueprints"
OP = {"Authorization": "Bearer operator"}
ADMIN = {"Authorization": "Bearer admin"}
VIEW = {"Authorization": "Bearer viewer"}
WEST = {"Authorization": "Bearer west"}


@pytest.fixture
def settings(tmp_path):
    return StudioSettings(
        database=tmp_path / "batch.sqlite",
        identities={
            "operator": Identity(workspace="east", user="Ari", role="operator"),
            "admin": Identity(workspace="east", user="Mo", role="admin"),
            "viewer": Identity(workspace="east", user="Kai", role="viewer"),
            "west": Identity(workspace="west", user="Ari", role="admin"),
        },
        redactions=("never-store",),
        max_active=1,
    )


@pytest.fixture
def client(settings):
    with TestClient(create_studio_app(settings=settings)) as http:
        yield http


def publish(client, previous=None):
    body = {
        "definition": {
            "name": "Intake",
            "nodes": [
                {"id": "first", "name": "Clean", "operation": "clean"},
                {
                    "id": "next",
                    "name": "Action",
                    "operation": "brief" if previous else "checklist",
                    "depends_on": ["first"],
                },
                {"id": "terms", "name": "Topics", "operation": "keywords"},
            ],
        },
        "request_key": uuid4().hex,
    }
    if previous:
        body.update(blueprint_id=previous["blueprint_id"], base_version=previous["version"])
    response = client.post(BLUEPRINTS, headers=OP, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def payload(flow):
    return {
        "workflow_id": flow["id"],
        "request_key": uuid4().hex,
        "name": "Weekly notes",
        "prompts": ["  Ship   it.", "Book the room.", "Book the room."],
    }


def create(client, body):
    response = client.post(BATCHES, headers=OP, json=body)
    assert response.status_code == 202, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def wait(client, batch):
    for row in batch["rows"]:
        response = client.get(f"{RUNS}/{row['run_id']}/events", headers=VIEW)
        assert response.status_code == 200
    return client.get(f"{BATCHES}/{batch['id']}", headers=VIEW).json()


def test_pinned_ordered_multi_output_replay_after_reconnection(client, settings):
    first = publish(client)
    publish(client, first)
    body = payload(first)
    with ThreadPoolExecutor(max_workers=2) as executor:
        a, b = executor.map(lambda _: create(client, body), range(2))
    assert a["id"] == b["id"]
    assert len(client.get(RUNS, headers=VIEW).json()["runs"]) == 3
    batch = wait(client, a)
    assert batch["version"] == 1
    assert batch["output_ids"] == ["next", "terms"]
    assert batch["total"] == batch["completed"] == 3
    assert [row["prompt"] for row in batch["rows"]] == body["prompts"]
    assert len({r["run_id"] for r in batch["rows"]}) == 3
    assert batch["rows"][0]["outputs"] == {"next": "- [ ] Ship it.", "terms": "ship × 1"}
    assert batch["rows"][1]["cost_usd"] == 0.0
    assert batch["rows"][2]["outputs"]["next"] == "- [ ] Book the room."
    summary = client.get(BATCHES, headers=VIEW).json()
    assert summary == {
        "limit": 8,
        "batches": [{k: v for k, v in batch.items() if k not in ("rows", "output_ids")}],
    }
    assert client.post(BATCHES, headers=OP, json={**body, "prompts": ["other"]}).status_code == 409
    assert client.post(BATCHES, headers=ADMIN, json=body).status_code == 409
    with TestClient(create_studio_app(settings=settings)) as second:
        assert create(second, body) == batch
    with settings.connect() as db:
        assert (
            db.execute("SELECT count(*) FROM studio_audit WHERE action='batch.created'").fetchone()[
                0
            ]
            == 1
        )


def test_workspace_and_role_boundaries(client):
    body = payload(publish(client))
    assert client.post(BATCHES, json=body).status_code == 401
    assert client.post(BATCHES, headers=VIEW, json=body).status_code == 403
    assert client.post(BATCHES, headers=WEST, json=body).status_code == 404
    batch = create(client, body)
    endpoint = f"{BATCHES}/{batch['id']}"
    assert client.get(BATCHES, headers=WEST).json()["batches"] == []
    assert client.get(endpoint, headers=WEST).status_code == 404
    assert client.post(endpoint + "/cancel", headers=WEST).status_code == 404
    assert client.post(endpoint + "/cancel", headers=VIEW).status_code == 403
    assert client.get(endpoint, headers=VIEW).status_code == 200


def test_validation_and_redaction_before_queue(client, settings):
    body = payload(publish(client))
    invalid = [
        {"prompts": ["a", "   "]},
        {"prompts": [""]},
        {"prompts": []},
        {"prompts": ["x" * 4001]},
        {"prompts": [1]},
        {"prompts": ["x"] * 9},
        {"prompts": ["ok", "password=bad-value"]},
        {"name": "never-store"},
        {"name": " "},
        {"request_key": "new request"},
        {"workflow_id": "release-plan"},
        {"author": "Mo"},
    ]
    for change in invalid:
        result = client.post(BATCHES, headers=OP, json={**body, **change})
        assert result.status_code == 422, result.text
        assert "never-store" not in result.text and "bad-value" not in result.text
    assert client.get(BATCHES, headers=VIEW).json()["batches"] == []
    with settings.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 0


def test_atomic_admission_pause_and_cancel(client, settings, monkeypatch):
    monkeypatch.setattr(RunStore, "ready", lambda self: False)
    body = payload(publish(client))
    settings.pause(settings.identities["admin"], True)
    assert client.post(BATCHES, headers=OP, json=body).status_code == 403
    settings.pause(settings.identities["admin"], False)
    initial = create(client, {**body, "request_key": "full", "prompts": ["go"] * 6})
    assert initial["queued"] == 6
    assert client.post(BATCHES, headers=OP, json=body).status_code == 429
    assert len(client.get(RUNS, headers=VIEW).json()["runs"]) == 6
    assert len(client.get(BATCHES, headers=VIEW).json()["batches"]) == 1
    store = RunStore(settings)
    job = store.claim()
    store.fail(job, "timeout", "The agent run timed out.")
    assert store.claim()
    path = f"{BATCHES}/{initial['id']}/cancel"
    cancelled = client.post(path, headers=OP).json()
    assert cancelled["cancelled"] == 5 and cancelled["failed"] == 1
    assert cancelled["rows"][0]["error"] == "The agent run timed out."
    assert client.post(path, headers=OP).json() == cancelled
    with settings.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM studio_audit WHERE action='batch.cancelled'"
            ).fetchone()[0]
            == 1
        )
    assert create(client, body)["queued"] == 3
    settings.pause(settings.identities["admin"], True)
    assert create(client, body)["queued"] == 3


def test_retention_hides_deleted_rows_and_never_relaunches(client, settings):
    body = payload(publish(client))
    batch = wait(client, create(client, body))
    endpoint = f"{BATCHES}/{batch['id']}"
    first_id = batch["rows"][0]["run_id"]
    assert client.delete(f"{RUNS}/{first_id}", headers=ADMIN).status_code == 200
    replay = create(client, body)
    assert replay["expired"] == 1
    assert replay["rows"][0] == {"status": "expired"}
    assert replay["rows"][1:] == batch["rows"][1:]
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET finished=?", (time.time() - 31 * 86400,))
    assert client.get(endpoint, headers=VIEW).status_code == 404
    assert client.get(BATCHES, headers=VIEW).json()["batches"] == []
    RunStore(settings).purge()
    assert client.post(BATCHES, headers=OP, json=body).status_code == 404
    with settings.connect() as db:
        assert db.execute("SELECT count(*) FROM workflow_runs").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM studio_batch_rows").fetchone()[0] == 0
        assert tuple(db.execute("SELECT name,author FROM studio_batches").fetchone()) == (
            None,
            None,
        )

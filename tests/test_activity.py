"""Timeline scope, privacy, filters and consistency over real SQLite audit rows."""

import time
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from aetheragents.studio import create_studio_app
from aetheragents.workspace import Identity, StudioSettings

API = "/studio/api/activity"
READER = {"Authorization": "Bearer east-token"}
EAST = Identity(workspace="east", user="Ben", role="viewer")
WEST = Identity(workspace="west", user="Ava", role="operator")


@pytest.fixture
def settings(tmp_path):
    return StudioSettings(
        database=tmp_path / "activity.db",
        identities={"east-token": EAST, "west-token": WEST},
        retention_days=10,
        redactions=("sensitive",),
    )


@pytest.fixture
def client(settings):
    with TestClient(create_studio_app(settings=settings)) as http:
        yield http


def activity(client, status=200, **params):
    response = client.get(API, headers=READER, params=params)
    assert response.status_code == status, response.text
    if status == 200:
        assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_scope_redaction_and_restricted_workflows(settings, client):
    hidden, public = uuid4().hex, uuid4().hex
    with settings.connect() as db:
        settings.audit(db, WEST, "launch.approve", "other@1")
        settings.audit(db, EAST, "deployment.promote", "sensitive@1")
        person = Identity(workspace="east", user="sensitive operator", role="operator")
        settings.audit(db, person, "discussion.start", "secret=should-never-leak")
        for key, flow in [(hidden, "local-secret"), (public, "brief")]:
            db.execute(
                """INSERT INTO workflow_runs(id,workspace,workflow_id,request_key,digest,
                catalog_revision,created,status,snapshot) VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    key,
                    "east",
                    flow,
                    key,
                    "digest",
                    "revision",
                    time.time(),
                    "queued",
                    '{"prompt":"PRIVATE"}',
                ),
            )
            settings.audit(db, EAST, "run.created", key)
        settings.audit(db, EAST, "blueprint.published", "local-secret")
    assert client.get(API).status_code == 401
    data = activity(client, workspace="west")
    assert data["sampled"] == data["total"] == 3
    assert data["actors"] == ["[redacted] operator", "Ben"]
    assert data["endpoints"] == []
    assert data["families"] == ["deployment", "discussion", "run"]
    latest, discussion, deployment = data["events"]
    assert latest["route"] == f"runs/{public}"
    assert discussion["subject"] == "[redacted]"
    assert deployment["subject"] == "[redacted]@1"
    assert deployment["route"] is None and deployment["endpoint"] is None
    assert sum(b["count"] for b in data["buckets"]) == 3
    for word in ("sensitive", "should-never-leak", "other", "PRIVATE", "local-secret", hidden):
        assert word not in str(data)
        assert activity(client, q=word)["total"] == 0
    assert activity(client, q="redacted")["total"] == 2
    other = client.get(API, headers={"Authorization": "Bearer west-token"}).json()
    assert other["endpoints"] == ["other"]


def test_endpoint_history_and_cross_filters(settings, client):
    report = uuid4().hex
    with settings.connect() as db:
        for action, subject in [
            ("deployment.promote", "notes@1"),
            ("health.policy", "notes@2"),
            ("launch.request", f"notes@1/{report}"),
            ("deployment.run", f"notes-v2@1/{uuid4().hex}"),
            ("health.resolve", "notes-v2@2"),
        ]:
            settings.audit(db, EAST, action, subject)
    page = activity(client, endpoint="notes")
    assert page["endpoints"] == ["notes", "notes-v2"]
    assert [e["route"] for e in page["events"]] == [
        f"launches/notes/{report}",
        "monitoring/notes",
        "deployments/notes",
    ]
    assert activity(client, q="NOTE BEN PolICy", actor="Ben")["total"] == 1
    assert activity(client, actor="ben")["total"] == 0
    assert (
        activity(client, family="health", endpoint="notes", action="health.resolve")["total"] == 0
    )
    assert activity(client, family="health", action="health.resolve")["total"] == 1
    assert activity(client, q="%")["total"] == 0


def test_retention_boundaries_and_fit(settings, client):
    end = int(time.time()) - 5
    with settings.connect() as db:
        for i, delta in enumerate([0, 3600, 3601, 86400, 86401, 11 * 86400]):
            db.execute(
                "INSERT INTO studio_audit(workspace,actor,at,action,subject) VALUES(?,?,?,?,?)",
                ("east", "Ben", end - delta, "health.policy", f"notes@{i}"),
            )
    assert activity(client, hours=2160)["total"] == 5
    assert activity(client, hours=24, as_of=end - 11 * 86400)["total"] == 0
    page = activity(client, hours=24, as_of=end)
    buckets = page["buckets"]
    assert len(buckets) == 24
    assert (buckets[0]["count"], buckets[-2]["count"], buckets[-1]["count"]) == (1, 1, 2)
    last = activity(client, hours=24, as_of=end, bucket=23)
    assert last["buckets"] == buckets and last["total"] == 2
    assert [e["subject"] for e in last["events"]] == ["notes@0", "notes@1"]
    fitted = activity(client, as_of=end, fit=True)["buckets"]
    assert fitted[0]["start"] == end - 86401
    assert fitted[-1]["end"] == end
    assert sum(b["count"] for b in fitted) == 5
    filtered = activity(client, as_of=end, fit=True, q="notes@0", bucket=27)
    assert filtered["total"] == 1 and filtered["buckets"][0]["start"] == end - 86401


def test_cursor_order_and_snapshot(settings, client):
    stamp = time.time() - 10
    with settings.connect() as db:
        # Ties order by descending ID. Newer timestamps win even when appended first.
        rows = [
            ("east", "Ben", stamp - offset, "health.policy", f"notes@{i}")
            for i, offset in enumerate([0, 1, 0, 0, 1])
        ]
        db.executemany(
            "INSERT INTO studio_audit(workspace,actor,at,action,subject) VALUES(?,?,?,?,?)", rows
        )
    first = activity(client, limit=2)
    with settings.connect() as db:
        settings.audit(db, EAST, "health.policy", "notes@5")
    assert activity(client)["total"] == 6
    second = activity(client, limit=2, as_of=first["as_of"], before=first["next_before"])
    last = activity(client, limit=2, as_of=first["as_of"], before=second["next_before"])
    assert first["buckets"] == second["buckets"] == last["buckets"]
    assert first["total"] == last["total"] == 5
    assert last["next_before"] is None
    events = first["events"] + second["events"] + last["events"]
    assert [e["subject"] for e in events] == ["notes@3", "notes@2", "notes@0", "notes@4", "notes@1"]
    activity(client, status=409, before=first["next_before"], family="launch")
    activity(client, status=409, before=123456)


def test_sample_bound(settings, client):
    stamp = time.time() - 2
    with settings.connect() as db:
        db.executemany(
            "INSERT INTO studio_audit(workspace,actor,at,action,subject) VALUES(?,?,?,?,?)",
            (("east", "Ben", stamp, "health.policy", f"notes@{i}") for i in range(2001)),
        )
    page = activity(client, limit=100)
    assert page["sampled"] == page["total"] == 2000 and page["partial"]
    assert len(page["events"]) == 100
    assert page["events"][0]["subject"] == "notes@2000"
    assert activity(client, q="notes@0")["total"] == 0


def test_query_validation(client):
    assert activity(client)["events"] == []
    for invalid in [
        {"bucket": -1},
        {"bucket": 24, "hours": 24},
        {"limit": 0},
        {"limit": 101},
        {"before": 0},
        {"hours": 25},
        {"actor": "a" * 161},
        {"q": "a" * 161},
        {"endpoint": "../run"},
        {"as_of": "inf"},
        {"as_of": "NaN"},
    ]:
        activity(client, status=422, **invalid)

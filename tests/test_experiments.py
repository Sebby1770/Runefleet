"""Paired experiments execute, grade and release the exact pinned candidate."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from aetheragents.runstore import RunStore
from aetheragents.studio import create_studio_app
from aetheragents.workspace import Identity, StudioSettings

API = "/studio/api/"
ROOT = API + "experiments"
OP = {"Authorization": "Bearer operator"}
ADMIN = {"Authorization": "Bearer admin"}
VIEW = {"Authorization": "Bearer viewer"}
WEST = {"Authorization": "Bearer west"}

CASES = [
    {
        "name": "Checklist",
        "prompt": "Review notes",
        "checks": [{"kind": "equals", "node": "tasks", "value": "- [ ] Review notes"}],
    },
    {
        "name": "Keep date",
        "prompt": "Meet on Monday",
        "checks": [{"kind": "contains", "node": "tasks", "value": "Monday"}],
    },
]


@pytest.fixture
def settings(tmp_path):
    return StudioSettings(
        database=tmp_path / "lab.sqlite",
        identities={
            "operator": Identity(user="Maya", workspace="east", role="operator"),
            "admin": Identity(user="Ash", workspace="east", role="admin"),
            "viewer": Identity(user="Yuri", workspace="east", role="viewer"),
            "west": Identity(user="Maya", workspace="west", role="admin"),
        },
        workflow_workspace="east",
        redactions=("do-not-store",),
        max_active=1,
    )


@pytest.fixture
def client(settings):
    with TestClient(create_studio_app(settings=settings)) as http:
        yield http


def post(client, path, body=None, status=201, headers=OP):
    r = client.post(path, json=body, headers=headers)
    assert r.status_code == status, r.text
    if r.is_success:
        assert r.headers["cache-control"] == "no-store"
    return r.json()


def get(client, path, status=200, headers=VIEW):
    r = client.get(path, headers=headers)
    assert r.status_code == status, r.text
    if r.is_success:
        assert r.headers["cache-control"] == "no-store"
    return r.json()


def trial_plan(client, *, profile=False, cases=CASES):
    node = {"id": "tasks", "name": "Actions", "operation": "clean"}
    definition = {
        "name": "Team notes",
        "nodes": [node, {"id": "words", "name": "Terms", "operation": "keywords"}],
    }
    old = post(client, API + "blueprints", {"request_key": uuid4().hex, "definition": definition})
    if profile:
        node.update(operation="agent", profile_id="action-items", profile_revision="v1")
    else:
        node.update(operation="checklist")
    new = post(
        client,
        API + "blueprints",
        {
            "request_key": uuid4().hex,
            "definition": definition,
            "blueprint_id": old["blueprint_id"],
            "base_version": 1,
        },
    )
    suite = post(
        client,
        API + "test-suites",
        {"blueprint_id": old["blueprint_id"], "name": "Requirements", "cases": cases},
    )
    return {
        "name": "Checklist upgrade",
        "baseline_id": old["id"],
        "candidate_id": new["id"],
        "suite_id": suite["id"],
        "suite_version": 1,
        "request_key": uuid4().hex,
    }


def wait(client, key):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        detail = get(client, ROOT + "/" + key)
        if detail["verdict"] != "pending":
            return detail
        time.sleep(0.05)
    pytest.fail("Timed out waiting for durable experiment jobs.")


def test_experiment_pairs_concurrent_replay_and_handoff(client, settings):
    body = dict(trial_plan(client), repeats=2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: post(client, ROOT, body, 202), range(2))
    assert first["id"] == second["id"]
    done = wait(client, first["id"])
    assert post(client, ROOT, body, 202) == done
    post(client, ROOT, {**body, "repeats": 1}, 409)
    post(client, ROOT, body, 409, ADMIN)
    assert done["status"] == "completed" and done["verdict"] == "pass"
    assert done["report_id"] is None and done["reasons"] == []
    assert done["total"] == done["finished"] == done["completed"] == 8
    assert done["candidate"]["passed"] == done["candidate"]["evaluated"] == 4
    assert done["candidate"]["pass_pct"] == 100 and done["candidate"]["checks_passed"] == 4
    assert done["baseline"]["pass_pct"] == 50 and done["baseline"]["checks_passed"] == 2
    assert done["improvements"] == 1 and done["regressions"] == done["flaky"] == 0
    assert done["candidate"]["cost_usd"] == 0 and done["candidate"]["tokens"] > 0
    assert done["candidate"]["p95_ms"] == max(
        t["duration_ms"] for c in done["cases"] for t in c["candidate"]
    )
    assert [c["change"] for c in done["cases"]] == ["improvement", "unchanged"]
    assert done["cases"][0]["candidate"][1]["checks"][0]["actual"] == "- [ ] Review notes"
    assert get(client, ROOT) == {
        "limit": 8,
        "experiments": [{k: v for k, v in done.items() if k != "cases"}],
    }
    path = ROOT + "/" + done["id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(lambda h: post(client, path + "/report", headers=h), [ADMIN, OP])
    assert a == b and get(client, path)["report_id"] == a["report_id"]
    report = get(client, API + "test-reports/" + a["report_id"])
    assert report["passed"] == 2
    assert report["workflow_id"] == body["candidate_id"]
    assert [c["run_id"] for c in report["cases"]] == [
        c["candidate"][0]["run_id"] for c in done["cases"]
    ]
    registry = get(client, API + "deployments")
    assert registry["deployments"] == []
    assert [d["report_id"] for d in registry["candidates"]] == [a["report_id"]]
    with settings.connect() as db:
        runs = db.execute("SELECT id,workflow_id FROM workflow_runs ORDER BY rowid").fetchall()
        assert [r["workflow_id"] for r in runs] == [body["baseline_id"], body["candidate_id"]] * 4
        assert [r["id"] for r in runs] == [
            case[side][i]["run_id"]
            for i in range(2)
            for case in done["cases"]
            for side in ("baseline", "candidate")
        ]
        for action in ("experiment.created", "experiment.report", "test_report.graded"):
            assert (
                db.execute(
                    "SELECT count(*) FROM studio_audit WHERE action=?", (action,)
                ).fetchone()[0]
                == 1
            )


def test_later_failed_case_blocks_regrading_an_older_experiment(client, settings):
    plan = trial_plan(client)
    done = wait(client, post(client, ROOT, plan, 202)["id"])
    assert done["verdict"] == "pass"
    old_a, old_b = [c["candidate"][0]["run_id"] for c in done["cases"]]
    workflow = plan["candidate_id"]

    def run(case, *, max_tokens=None):
        settings.max_tokens = max_tokens
        body = {
            "workflow_id": workflow,
            "prompt": CASES[case]["prompt"],
            "request_key": uuid4().hex,
        }
        key = post(client, API + "runs", body, 202)["id"]
        assert client.get(API + "runs/" + key + "/events", headers=VIEW).status_code == 200
        return key

    def grade(a, b, baseline=None):
        return post(
            client,
            API + "test-reports",
            {
                "workflow_id": workflow,
                "suite_id": plan["suite_id"],
                "suite_version": 1,
                "run_ids": [a, b],
                "baseline_id": baseline,
            },
        )

    def promote(report, status):
        return post(
            client,
            API + "deployments/notes",
            {
                "action": "promote",
                "base_revision": 0,
                "report_id": report["id"],
                "request_key": uuid4().hex,
            },
            status,
        )

    later_a = run(0)
    failed_b = run(1, max_tokens=1)
    failed = grade(later_a, failed_b)
    assert [c["passed"] for c in failed["cases"]] == [True, False]
    # A previously successful experiment cannot create a release report after this failure.
    post(client, ROOT + "/" + done["id"] + "/report", status=409)
    assert get(client, ROOT + "/" + done["id"])["report_id"] is None
    stale = grade(old_a, old_b, failed["id"])
    assert stale["passed"] == 2 and stale["created"] >= failed["created"]
    assert get(client, API + "deployments")["candidates"] == []
    promote(stale, 409)

    # A tie on finish time still respects run order. Refreshing A cannot repair B.
    with settings.connect() as db:
        db.execute(
            "UPDATE workflow_runs SET finished=(SELECT finished FROM workflow_runs WHERE id=?) WHERE id=?",
            (failed_b, old_b),
        )
    promote(grade(run(0), old_b), 409)
    # A newer passing observation for B suffices. A never failed and can be reused.
    fresh = grade(old_a, run(1))
    assert promote(fresh, 201)["report_id"] == fresh["id"]


def test_regression_and_removed_node_grade_from_pinned_suite(client):
    body = trial_plan(client)
    body["candidate_id"], body["baseline_id"] = body["baseline_id"], body["candidate_id"]
    done = wait(client, post(client, ROOT, body, 202)["id"])
    assert done["verdict"] == "hold" and done["regressions"] == 1
    problem = done["cases"][0]
    assert problem["change"] == "regression"
    assert problem["candidate"][0]["passed"] is False
    assert "match" in problem["candidate"][0]["checks"][0]["reason"]
    assert done["reasons"] == problem["candidate"][0]["reasons"]
    post(client, ROOT + "/" + done["id"] + "/report", status=409)
    removed = post(
        client,
        API + "blueprints",
        {
            "request_key": uuid4().hex,
            "blueprint_id": done["blueprint_id"],
            "base_version": 2,
            "definition": {
                "name": "Removed step",
                "nodes": [{"id": "other", "name": "Other", "operation": "clean"}],
            },
        },
    )
    updated = dict(body, request_key=uuid4().hex, candidate_id=removed["id"])
    result = wait(client, post(client, ROOT, updated, 202)["id"])
    assert result["regressions"] == 2
    assert result["cases"][1]["candidate"][0]["checks"][0]["actual"] is None
    assert get(client, ROOT + "/" + done["id"]) == done


def test_workspace_boundaries_and_validation(client, settings):
    plan = trial_plan(client)
    post(client, ROOT, plan, 401, {})
    post(client, ROOT, plan, 403, VIEW)
    post(client, ROOT, plan, 404, WEST)
    other = trial_plan(client)
    for change in (
        {"repeats": 3},  # 12 jobs exceed limit
        {"repeats": 0},
        {"repeats": True},
        {"repeats": 1.2},
        {"name": "   "},
        {"name": "do-not-store"},
        {"name": "password=hidden"},
        {"candidate_id": plan["baseline_id"]},
        {"baseline_id": other["baseline_id"]},
        {"suite_id": other["suite_id"]},
        {"suite_version": 0},
        {"request_key": "two words"},
        {"max_cost_usd": 0},
        {"max_cost_usd": "0.3"},
        {"max_latency_ms": -1},
        {"max_latency_ms": 86400001},
        {"verdict": "pass"},
        {"author": "new owner"},
    ):
        error = post(client, ROOT, {**plan, **change}, 422)
        assert "do-not-store" not in str(error) and "password=hidden" not in str(error)
    post(client, ROOT, {**plan, "suite_version": 2}, 404)
    assert get(client, ROOT)["experiments"] == []
    settings.redactions += ("Review notes",)
    post(client, ROOT, plan, 422)
    settings.redactions = ()
    run = post(client, ROOT, plan, 202)
    path = ROOT + "/" + run["id"]
    assert get(client, ROOT, headers=WEST)["experiments"] == []
    get(client, path, 404, WEST)
    for action in ("/cancel", "/report"):
        post(client, path + action, status=403, headers=VIEW)
        post(client, path + action, status=404, headers=WEST)
    assert len(get(client, API + "runs")["runs"]) == 4


def test_atomic_admission_partial_cancellation_and_recovery(client, settings, monkeypatch):
    monkeypatch.setattr(RunStore, "ready", lambda self: False)
    body = trial_plan(client)
    settings.pause(settings.identities["admin"], True)
    post(client, ROOT, body, 403)
    settings.pause(settings.identities["admin"], False)
    queued = post(client, ROOT, body, 202)
    assert queued["queued"] == 4 and queued["status"] == "queued" and queued["verdict"] == "pending"
    assert queued["candidate"]["pass_pct"] is None
    path = ROOT + "/" + queued["id"]
    post(client, path + "/report", status=409)
    post(client, ROOT, {**body, "repeats": 2, "request_key": uuid4().hex}, 429)
    assert len(get(client, API + "runs")["runs"]) == 4
    assert len(get(client, ROOT)["experiments"]) == 1
    store = RunStore(settings)
    job = store.claim()
    store.fail(job, "timeout", "Timed out")
    assert store.claim()
    active = get(client, path)
    assert active["running"] == 1 and active["failed"] == 1 and active["finished"] == 1
    stopped = post(client, path + "/cancel", status=200)
    assert stopped["status"] == "cancelled" and stopped["verdict"] == "hold"
    assert stopped["cancelled"] == 3 and stopped["failed"] == 1
    assert stopped["cases"][0]["change"] == "incomplete"
    assert post(client, path + "/cancel", status=200) == stopped
    settings.pause(settings.identities["admin"], True)
    assert post(client, ROOT, body, 202) == stopped
    with settings.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM studio_audit WHERE action='experiment.cancelled'"
            ).fetchone()[0]
            == 1
        )


def test_restart_resumes_previously_admitted_runs(settings, monkeypatch):
    with monkeypatch.context() as mp:
        mp.setattr(RunStore, "ready", lambda self: False)
        with TestClient(create_studio_app(settings=settings)) as http:
            body = trial_plan(http)
            queued = post(http, ROOT, body, 202)
    with TestClient(create_studio_app(settings=settings)) as http:
        done = wait(http, queued["id"])
        assert post(http, ROOT, body, 202) == done
        assert done["verdict"] == "pass" and done["completed"] == 4


def test_expired_evidence_preserves_slots_and_deduplication(client, settings):
    plan = trial_plan(client)
    done = wait(client, post(client, ROOT, plan, 202)["id"])
    identifier = done["cases"][0]["candidate"][0]["run_id"]
    path = ROOT + "/" + done["id"]
    report = post(client, path + "/report")
    assert client.delete(API + "runs/" + identifier, headers=ADMIN).status_code == 200
    after = post(client, ROOT, plan, 202)
    assert after["verdict"] == "hold" and after["status"] == "expired" and after["expired"] == 1
    assert after["report_id"] is None
    assert after["cases"][0]["candidate"][0]["run_id"] is None
    assert after["cases"][1] == done["cases"][1]
    get(client, API + "test-reports/" + report["report_id"], 404)
    post(client, path + "/report", status=409)
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET finished=?", (time.time() - 31 * 86400,))
    get(client, path, 404)
    assert get(client, ROOT)["experiments"] == []
    RunStore(settings).purge()
    post(client, ROOT, plan, 404)
    with settings.connect() as db:
        assert db.execute("SELECT count(*) FROM workflow_runs").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM studio_experiment_trials").fetchone()[0] == 0
        assert tuple(db.execute("SELECT name,author FROM studio_experiments").fetchone()) == (
            None,
            None,
        )


def test_limit_boundaries_and_flaky_verdict(client, settings):
    # Control both clocks and reported prices to exercise exact boundary behavior.
    # A real graph supplies the observed outputs and checks.
    plan = dict(
        trial_plan(client, cases=CASES[1:]), repeats=3, max_cost_usd=0.3, max_latency_ms=1000
    )
    done = wait(client, post(client, ROOT, plan, 202)["id"])
    path = ROOT + "/" + done["id"]
    trials = done["cases"][0]["candidate"]
    with settings.connect() as db:
        for i, trial in enumerate(trials):
            key = trial["run_id"]
            recorded = db.execute(
                "SELECT snapshot FROM workflow_runs WHERE id=?", (key,)
            ).fetchone()
            state = json.loads(recorded["snapshot"])
            state["nodes"]["tasks"]["cost_usd"] = 0.1
            state["nodes"]["words"]["cost_usd"] = [0.2, 0.21, None][i]
            db.execute(
                "UPDATE workflow_runs SET snapshot=?,began=finished-? WHERE id=?",
                (json.dumps(state), [1, 1.5, 0.5][i], key),
            )
    checked = get(client, path)
    assert checked["candidate"]["pass_pct"] == 33.33
    assert checked["candidate"]["p95_ms"] == 1500
    assert checked["candidate"]["cost_usd"] is None
    assert checked["candidate"]["checks_passed"] == 3
    assert checked["verdict"] == "hold" and checked["flaky"] == 1
    assert checked["cases"][0]["change"] == "flaky"
    a, b, c = checked["cases"][0]["candidate"]
    assert a["passed"] and a["cost_usd"] == 0.3 and a["duration_ms"] == 1000
    assert b["reasons"] == ["Latency limit exceeded", "Cost limit exceeded"]
    assert c["reasons"] == ["Cost unavailable"]
    post(client, path + "/report", status=409)


def test_stale_suite_refuses_report_without_leaving_partial_evidence(client, settings):
    plan = trial_plan(client)
    done = wait(client, post(client, ROOT, plan, 202)["id"])
    key = done["id"]
    post(
        client,
        API + "test-suites",
        {
            "blueprint_id": done["blueprint_id"],
            "suite_id": done["suite_id"],
            "name": "Current requirements",
            "cases": CASES[:1],
            "base_version": 1,
        },
    )
    assert done["verdict"] == "pass" and done["suite_version"] == 1
    post(client, ROOT + "/" + key + "/report", status=409)
    assert get(client, ROOT + "/" + key) == done
    with settings.connect() as db:
        for table in ("studio_test_evidence", "studio_test_reports"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0


def test_profile_cost_missing_and_restart_with_unavailable_agent(settings):
    profile = Path(__file__).resolve().parents[1] / "examples" / "studio_agents.py"
    cases = [
        {
            "name": "Commitment",
            "prompt": "Maya will publish the guide.",
            "checks": [{"kind": "contains", "node": "tasks", "value": "Maya"}],
        }
    ]
    with TestClient(create_studio_app(settings=settings, agent_file=profile)) as http:
        plan = dict(trial_plan(http, profile=True, cases=cases), max_cost_usd=1)
        done = wait(http, post(http, ROOT, plan, 202)["id"])
        assert done["candidate"]["cost_usd"] is None
        assert done["candidate"]["checks_passed"] == 1
        assert done["verdict"] == "hold" and done["reasons"] == ["Cost unavailable"]
        allowed = dict(plan, request_key=uuid4().hex, max_cost_usd=None)
        passed = wait(http, post(http, ROOT, allowed, 202)["id"])
        assert passed["verdict"] == "pass"
    with TestClient(create_studio_app(settings=settings)) as http:
        assert post(http, ROOT, allowed, 202) == passed
        post(http, ROOT + "/" + passed["id"] + "/report", status=409)
        post(http, ROOT, dict(plan, request_key=uuid4().hex), 409)


def test_grade_full_text_before_truncating_preview(client, settings):
    prompt = "x" * 3000 + " deadline"
    body = trial_plan(
        client,
        cases=[
            {
                "name": "Late term",
                "prompt": prompt,
                "checks": [{"node": "tasks", "kind": "contains", "value": "deadline"}],
            }
        ],
    )
    done = wait(client, post(client, ROOT, body, 202)["id"])
    check = done["cases"][0]["candidate"][0]["checks"][0]
    assert check["passed"] and check["truncated"] and len(check["actual"]) == 2000
    assert "deadline" not in check["actual"]
    settings.redactions = ("deadline", "xxx")
    redacted = get(client, ROOT + "/" + done["id"])
    assert "deadline" not in json.dumps(redacted) and "xxx" not in json.dumps(redacted)


def test_terminal_index_rechecks_visibility_redactions_and_report(client, settings, monkeypatch):
    from aetheragents import experiments

    plan = trial_plan(client)
    done = wait(client, post(client, ROOT, plan, 202)["id"])
    path = ROOT + "/" + done["id"]
    assert get(client, ROOT)["experiments"][0]["report_id"] is None
    saved = post(client, path + "/report")
    with monkeypatch.context() as mp:
        # A second index request must skip all snapshots for terminal, retained results.
        mp.setattr(
            experiments, "_evaluate", lambda *a, **kw: pytest.fail("Regraded a cached result")
        )
        assert not get(client, ROOT, headers=WEST)["experiments"]
        settings.redactions = ("Requirements", "Checklist", "Team notes", "Maya")
        current = get(client, ROOT)["experiments"][0]
        assert current["report_id"] == saved["report_id"]
        assert all(secret not in str(current) for secret in settings.redactions)
        mp.setattr(settings, "workflow_allowed", lambda scope, key: key != plan["baseline_id"])
        assert get(client, ROOT)["experiments"] == []
    settings.redactions = ()
    with settings.connect() as db:
        db.execute(
            "UPDATE workflow_runs SET finished=? WHERE id=?",
            (time.time() - 31 * 86400, done["cases"][0]["baseline"][0]["run_id"]),
        )
    stale = get(client, ROOT)["experiments"][0]
    assert stale["expired"] == 1 and stale["verdict"] == "hold" and stale["report_id"] is None
    run = done["cases"][1]["candidate"][0]["run_id"]
    assert client.delete(API + "runs/" + run, headers=ADMIN).status_code == 200
    assert get(client, ROOT)["experiments"][0]["expired"] == 2


def test_index_returns_only_latest_thirty_compact_summaries(client, monkeypatch):
    monkeypatch.setattr(RunStore, "ready", lambda self: False)
    body = trial_plan(
        client,
        cases=[
            {
                "name": "Long case",
                "prompt": "keep out of index " + "w" * 3900,
                "checks": [{"kind": "contains", "node": "tasks", "value": "x" * 6000}],
            }
        ],
    )
    newest = []
    for _ in range(31):
        key = post(client, ROOT, dict(body, request_key=uuid4().hex), 202)["id"]
        post(client, ROOT + "/" + key + "/cancel", status=200)
        newest.insert(0, key)
    result = get(client, ROOT)
    assert [item["id"] for item in result["experiments"]] == newest[:30]
    assert "keep out of index" not in str(result)
    assert len(json.dumps(result)) < 65536
    assert get(client, ROOT) == result

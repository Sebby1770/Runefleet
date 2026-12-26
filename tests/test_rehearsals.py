"""Exercise rehearsal admission and evidence against real deployment requests."""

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
from runefleet.client import Rehearsal, RehearsalIndex, RehearsalSource

API = "/studio/api/"
ROOT = API + "rehearsals"
SOURCE = ROOT + "/source/notes"
DEPLOY = API + "deployments/notes"
HEALTH = API + "health/notes"
OP = {"Authorization": "Bearer editor"}
VIEW = {"Authorization": "Bearer reader"}
ADMIN = {"Authorization": "Bearer owner"}
OTHER = {"Authorization": "Bearer west"}


@pytest.fixture
def settings(tmp_path):
    return StudioSettings(
        database=tmp_path / "rehearsals.db",
        max_active=1,
        workflow_workspace="east",
        identities={
            "editor": Identity(workspace="east", user="Ava", role="operator"),
            "reader": Identity(workspace="east", user="Ben", role="viewer"),
            "owner": Identity(workspace="east", user="Chris", role="admin"),
            "west": Identity(workspace="west", user="Ava", role="operator"),
        },
        redactions=("do-not-replay",),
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


def submit(client, prompt, workflow_id=None):
    path = API + "runs" if workflow_id else DEPLOY + "/runs"
    body = {"prompt": prompt, "request_key": uuid4().hex}
    if workflow_id:
        body["workflow_id"] = workflow_id
    run_id = post(client, path, body, 202)["id"]
    assert client.get(API + "runs/" + run_id + "/events", headers=VIEW).status_code == 200
    return run_id


def publish(client, prior=None, profile=False):
    node = {"id": "tasks", "name": "Actions", "operation": "clean"}
    body = {"definition": {"name": "Team notes", "nodes": [node]}, "request_key": uuid4().hex}
    if prior:
        body.update(blueprint_id=prior["blueprint_id"], base_version=prior["version"])
        node.update(operation="checklist")
    if profile:
        node.update(operation="agent", profile_id="action-items", profile_revision="v1")
    return post(client, API + "blueprints", body)


def setup_plan(client, *prompts, profile=False):
    current = publish(client)
    candidate = publish(client, current, profile)
    sample = "Review the pilot."
    suite = post(
        client,
        API + "test-suites",
        {
            "name": "Preserve instructions",
            "blueprint_id": current["blueprint_id"],
            "cases": [
                {
                    "name": "Pilot",
                    "prompt": sample,
                    "checks": [{"node": "tasks", "kind": "contains", "value": "pilot"}],
                }
            ],
        },
    )
    report = post(
        client,
        API + "test-reports",
        {
            "workflow_id": current["id"],
            "suite_id": suite["id"],
            "suite_version": 1,
            "run_ids": [submit(client, sample, current["id"])],
        },
    )
    post(
        client,
        DEPLOY,
        {
            "action": "promote",
            "request_key": uuid4().hex,
            "base_revision": 0,
            "report_id": report["id"],
        },
    )
    return {
        "endpoint": "notes",
        "name": "Check handoffs",
        "candidate_id": candidate["id"],
        "expected_revision": 1,
        "policy_version": 0,
        "request_key": uuid4().hex,
        "run_ids": [submit(client, p) for p in prompts],
    }


def wait(client, key):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        item = Rehearsal.model_validate(get(client, ROOT + "/" + key))
        if item.done:
            return item
        time.sleep(0.04)
    pytest.fail("Rehearsal did not finish")


def test_source_read_only_and_concurrent_submission_preserves_live_evidence(client, settings):
    prompts = ["Maya will publish the pilot.", "Check the draft.", "Check the pilot."]
    plan = setup_plan(client, *prompts)
    rule = {"base_version": 0, "required_text": "[ ]", "forbidden_text": "draft"}
    post(client, HEALTH + "/policy", rule)
    plan["policy_version"] = 1
    runs = get(client, API + "runs")
    health = get(client, HEALTH)
    source = RehearsalSource.model_validate(get(client, SOURCE))
    assert source.limit == 8 and not source.partial
    assert [r.prompt for r in source.runs] == list(reversed(prompts))
    assert [r.id for r in source.runs] == plan["run_ids"][::-1]
    assert all(r.selectable and not r.blocked_reason for r in source.runs)
    assert source.policy.version == 1 and source.workflow_version == 1
    assert [v.version for v in source.versions] == [2, 1] and all(
        v.available for v in source.versions
    )
    assert get(client, API + "runs") == runs and not get(client, ROOT)["rehearsals"]
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(lambda _: post(client, ROOT, plan, 202), range(4)))
    assert len({r["id"] for r in replies}) == 1
    job = wait(client, replies[0]["id"])
    assert job.verdict == "hold" and job.status == "completed" and not job.stale
    assert job.improvements == 2 and job.unchanged_breaches == 1 and job.regressions == 0
    assert job.changed_outputs == 3 and all(p.output_changed for p in job.pairs)
    assert [p.baseline.id for p in job.pairs] == plan["run_ids"]
    assert [p.prompt for p in job.pairs] == prompts
    assert job.pairs[1].candidate.reasons == ["Forbidden text found"]
    assert job.pairs[0].baseline.outputs == {"tasks": prompts[0]}
    assert job.pairs[0].candidate.outputs == {"tasks": "- [ ] " + prompts[0]}
    assert job.baseline.pass_pct == 0 and job.candidate.pass_pct == 66.67
    assert job.candidate.cost_usd == job.baseline.cost_usd == 0 and job.candidate.p95_ms is not None
    assert job.baseline.breached == 3 and job.candidate.breached == 1
    assert len(get(client, API + "runs")["runs"]) == len(runs["runs"]) + 3
    assert get(client, DEPLOY)["deployment"]["revision"] == 1
    after = get(client, HEALTH)
    assert after["runs"] == health["runs"] and after["incident"] == health["incident"]
    assert post(client, ROOT, plan, 202) == job.model_dump()
    index = RehearsalIndex.model_validate(get(client, ROOT))
    assert not index.partial and len(index.rehearsals) == 1
    assert index.rehearsals[0].model_dump() == job.model_dump(exclude={"policy", "pairs"})
    html = get(client, ROOT + "/" + job.id + "/brief")["html"]
    assert "Check handoffs" in html and "Maya" not in html and "draft" not in html
    with settings.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM studio_audit WHERE action='rehearsal.created'"
            ).fetchone()[0]
            == 1
        )


def test_stale_checks_never_regrade_history_or_rerun(client):
    plan = setup_plan(client, "Maya will publish tomorrow.")
    before = wait(client, post(client, ROOT, plan, 202)["id"])
    assert before.passes_check and before.candidate.passed == 1 and before.policy.version == 0
    post(client, HEALTH + "/policy", {"base_version": 0, "forbidden_text": "[ ]"})
    historical = Rehearsal.model_validate(post(client, ROOT, plan, 202))
    assert historical.stale and not historical.passes_check
    assert historical.model_dump() == dict(before.model_dump(), stale=True)
    assert get(client, ROOT)["rehearsals"][0]["stale"]
    post(client, ROOT, dict(plan, request_key=uuid4().hex), 409)
    new = dict(plan, request_key=uuid4().hex, policy_version=1)
    failed = wait(client, post(client, ROOT, new, 202)["id"])
    assert failed.regressions == 1 and failed.verdict == "hold" and not failed.stale
    assert failed.pairs[0].candidate.reasons == ["Forbidden text found"]
    post(client, DEPLOY, {"action": "pause", "request_key": uuid4().hex, "base_revision": 1})
    assert get(client, ROOT + "/" + failed.id)["stale"]
    post(client, ROOT, dict(new, request_key=uuid4().hex), 409)
    assert len(get(client, API + "runs")["runs"]) == 4


def test_workspace_and_selection_boundaries(client):
    plan = setup_plan(client, "Maya will publish.", "do-not-replay this")
    source = get(client, SOURCE)
    assert not source["runs"][0]["selectable"]
    assert not source["runs"][0]["prompt"] and "Redacted" in source["runs"][0]["blocked_reason"]
    post(client, ROOT, plan, 409)
    plan["run_ids"].pop()
    post(client, ROOT, plan, 403, VIEW)
    post(client, ROOT, plan, 404, OTHER)
    get(client, SOURCE, 404, OTHER)
    for fields, status in [
        ({"candidate_id": source["workflow_id"]}, 422),
        ({"candidate_id": publish(client)["id"]}, 422),
        ({"run_ids": []}, 422),
        ({"run_ids": plan["run_ids"] * 2}, 422),
        ({"run_ids": [uuid4().hex for _ in range(9)]}, 422),
        ({"run_ids": [uuid4().hex]}, 409),
        ({"run_ids": [submit(client, "Builder only.", source["workflow_id"])]}, 409),
        ({"prompt": "Injected input"}, 422),
        ({"expected_revision": True}, 422),
        ({"name": "do-not-replay"}, 422),
        ({"name": "   "}, 422),
    ]:
        post(client, ROOT, {**plan, **fields}, status)
    assert not get(client, ROOT)["rehearsals"]
    job = wait(client, post(client, ROOT, plan, 202)["id"])
    path = ROOT + "/" + job.id
    assert get(client, ROOT, headers=OTHER)["rehearsals"] == []
    get(client, path, 404, OTHER)
    get(client, path + "/brief", 404, OTHER)
    post(client, path + "/cancel", status=404, headers=OTHER)
    post(client, path + "/cancel", status=403, headers=VIEW)
    post(client, ROOT, dict(plan, name="New"), 409)
    post(client, ROOT, plan, 409, ADMIN)
    assert get(client, path) == job.model_dump()


def test_pause_atomic_queue_cancel_and_failed_candidate(client, settings, monkeypatch):
    plan = setup_plan(client, "One.", "Two.", "Three.", "Four.", "Five.")
    monkeypatch.setattr(RunStore, "ready", lambda self: False)
    settings.pause(settings.identities["owner"], True)
    post(client, ROOT, plan, 403)
    settings.pause(settings.identities["owner"], False)
    job = post(client, ROOT, plan, 202)
    assert job["status"] == "queued" and job["candidate"]["active"] == 5
    assert job["verdict"] == "pending" and job["finished"] == 0
    post(client, ROOT, dict(plan, request_key=uuid4().hex), 429)
    assert len(get(client, ROOT)["rehearsals"]) == 1
    assert len(get(client, API + "runs")["runs"]) == 11
    store = RunStore(settings)
    store.fail(store.claim(), "timeout", "Timed out")
    assert store.claim()
    path = ROOT + "/" + job["id"]
    active = get(client, path)
    assert active["status"] == "running" and active["finished"] == 1
    assert active["candidate"]["breached"] == 1
    stopped = Rehearsal.model_validate(post(client, path + "/cancel", status=200))
    assert stopped.status == "cancelled" and stopped.verdict == "hold" and stopped.done
    assert stopped.candidate.cancelled == 4 and stopped.baseline.passed == 5
    assert stopped.regressions == 1 and stopped.pairs[0].candidate.reasons == ["Execution failed"]
    assert post(client, path + "/cancel", status=200) == stopped.model_dump()
    assert post(client, ROOT, plan, 202) == stopped.model_dump()
    with settings.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM studio_audit WHERE action='rehearsal.cancelled'"
            ).fetchone()[0]
            == 1
        )


def test_restart_reuses_accepted_ids(settings, monkeypatch):
    with TestClient(create_studio_app(settings=settings)) as client:
        plan = setup_plan(client, "Reopen this one.", "And this one.")
        with monkeypatch.context() as mp:
            mp.setattr(RunStore, "ready", lambda self: False)
            job = post(client, ROOT, plan, 202)
    with TestClient(create_studio_app(settings=settings)) as client:
        done = wait(client, job["id"])
        assert done.passes_check
        assert [p.candidate.id for p in done.pairs] == [p["candidate"]["id"] for p in job["pairs"]]
        assert post(client, ROOT, plan, 202) == done.model_dump()


def test_removal_preserves_evidence_slots_and_dedupe(client, settings):
    plan = setup_plan(client, "An old request.", "An example.")
    job = wait(client, post(client, ROOT, plan, 202)["id"])
    path = ROOT + "/" + job.id
    get(client, ROOT)
    for run_id in [job.pairs[0].baseline.id, job.pairs[1].candidate.id]:
        assert client.delete(API + "runs/" + run_id, headers=ADMIN).status_code == 200
    partial = Rehearsal.model_validate(get(client, path))
    assert partial.status == "expired" and partial.verdict == "hold"
    assert partial.baseline.expired == partial.candidate.expired == 1
    assert all(p.change == "incomplete" and p.output_changed is None for p in partial.pairs)
    assert partial.pairs[0].prompt is None and partial.pairs[1].prompt == "An example."
    assert partial.pairs[0].candidate == job.pairs[0].candidate
    assert get(client, ROOT)["rehearsals"][0]["status"] == "expired"
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET finished=?", (time.time() - 31 * 86400,))
    get(client, path, 404)
    assert not get(client, ROOT)["rehearsals"]
    RunStore(settings).purge()
    post(client, ROOT, plan, 404)
    post(client, ROOT, dict(plan, name="Other"), 409)
    with settings.connect() as db:
        assert not db.execute("SELECT count(*) FROM studio_rehearsal_runs").fetchone()[0]
        assert tuple(db.execute("SELECT name,author FROM studio_rehearsals").fetchone()) == (
            None,
            None,
        )


def test_profile_limits_and_missing_dependency(settings):
    profile = Path(__file__).resolve().parents[1] / "examples" / "studio_agents.py"
    with TestClient(create_studio_app(settings=settings, agent_file=profile)) as client:
        plan = setup_plan(client, "Maya will review the notes.", profile=True)
        assert get(client, SOURCE)["versions"][0]["uses_profiles"]
        post(client, HEALTH + "/policy", {"base_version": 0, "max_cost_usd": 1})
        plan["policy_version"] = 1
        job = wait(client, post(client, ROOT, plan, 202)["id"])
        assert job.candidate.cost_usd is None and job.verdict == "hold"
        assert job.pairs[0].candidate.reasons == ["Cost unavailable"]
    with TestClient(create_studio_app(settings=settings)) as client:
        assert not get(client, SOURCE)["versions"][0]["available"]
        post(client, ROOT, dict(plan, request_key=uuid4().hex), 409)
        assert post(client, ROOT, plan, 202) == job.model_dump()


def test_filtered_history_and_terminal_cache_recheck_access_and_policy(
    client, settings, monkeypatch
):
    from aetheragents import rehearsals

    plan = setup_plan(client, "Keep this sample private.")
    before = wait(client, post(client, ROOT, plan, 202)["id"])
    newer = dict(plan, request_key=uuid4().hex, name="Second rehearsal")
    after = wait(client, post(client, ROOT, newer, 202)["id"])
    both = RehearsalIndex.model_validate(get(client, ROOT))
    assert not both.partial and [item.id for item in both.rehearsals] == [after.id, before.id]
    assert "Keep this sample" not in both.model_dump_json()
    url = ROOT + f"?candidate_id={after.candidate_id}&endpoint=notes&limit=1"
    for invalid in ("limit=0", "limit=31", "candidate_id=invalid", "endpoint=NOTES"):
        get(client, ROOT + "?" + invalid, 422)
    assert not get(client, ROOT + "?endpoint=another")["rehearsals"]
    assert not get(client, ROOT + "?candidate_id=" + before.workflow_id)["rehearsals"]
    assert not get(client, url, headers=OTHER)["rehearsals"]
    with monkeypatch.context() as patch:

        def unexpected(*args, **kwargs):
            pytest.fail("Cached summaries should not load snapshots")

        patch.setattr(rehearsals, "_evaluate", unexpected)
        page = RehearsalIndex.model_validate(get(client, url))
        assert page.partial and page.rehearsals == both.rehearsals[:1]
        post(client, HEALTH + "/policy", {"base_version": 0, "required_text": "New rule"})
        settings.redactions += ("Second",)
        refreshed = get(client, url)["rehearsals"][0]
        assert refreshed["stale"] and refreshed["name"] == "[redacted] rehearsal"
        patch.setattr(
            settings, "workflow_allowed", lambda workspace, wid: wid != before.candidate_id
        )
        assert get(client, url) == {"partial": False, "rehearsals": []}
        get(client, ROOT + "/" + before.id, 404)
    with settings.connect() as db:
        db.execute(
            "UPDATE workflow_runs SET finished=? WHERE id=?",
            (time.time() - 31 * 86400, after.pairs[0].candidate.id),
        )
    expired = get(client, url)["rehearsals"][0]
    assert expired["status"] == "expired" and expired["verdict"] == "hold"


def test_long_outputs_and_restricted_inputs(client, settings):
    import json

    plan = setup_plan(client, "Check this input.")
    job = wait(client, post(client, ROOT, plan, 202)["id"])
    prefix = "A" * 2100
    with settings.connect() as db:
        for run_id, suffix in (
            (job.pairs[0].baseline.id, "before"),
            (job.pairs[0].candidate.id, "after"),
        ):
            state = json.loads(
                db.execute("SELECT snapshot FROM workflow_runs WHERE id=?", (run_id,)).fetchone()[0]
            )
            state["nodes"]["tasks"]["output"] = prefix + suffix
            db.execute(
                "UPDATE workflow_runs SET snapshot=? WHERE id=?", (json.dumps(state), run_id)
            )
    after = Rehearsal.model_validate(get(client, ROOT + "/" + job.id))
    pair = after.pairs[0]
    assert pair.output_changed and pair.change == "unchanged"
    assert pair.candidate.outputs == pair.baseline.outputs == {"tasks": "A" * 2000}
    assert pair.candidate.truncated and pair.baseline.truncated
    assert after.changed_outputs == 1
    settings.redactions += ("Check this input",)
    assert not get(client, SOURCE)["runs"][0]["selectable"]
    post(client, ROOT, dict(plan, request_key=uuid4().hex), 409)
    assert get(client, ROOT + "/" + job.id)["pairs"][0]["prompt"] == "[redacted]."


def test_replays_only_selected_endpoint_across_revisions(client, monkeypatch):
    from aetheragents import health

    plan = setup_plan(client, "Draft a briefing.")
    original = get(client, DEPLOY)["deployment"]
    post(
        client,
        API + "deployments/mirror",
        {
            "action": "promote",
            "report_id": original["report_id"],
            "base_revision": 0,
            "request_key": uuid4().hex,
        },
    )
    other = post(
        client,
        API + "deployments/mirror/runs",
        {
            "prompt": "An unrelated endpoint.",
            "request_key": uuid4().hex,
        },
        202,
    )
    assert client.get(API + "runs/" + other["id"] + "/events", headers=VIEW).status_code == 200
    post(client, ROOT, dict(plan, run_ids=[other["id"]]), 409)

    for revision, action in enumerate(("pause", "resume"), 1):
        post(
            client,
            DEPLOY,
            {"action": action, "base_revision": revision, "request_key": uuid4().hex},
        )
    plan["expected_revision"] = 3
    plan["run_ids"].append(submit(client, "Send it on Friday."))
    with monkeypatch.context() as patch:
        patch.setattr(health, "_REQUESTS", 1)
        sample = get(client, SOURCE)
        assert sample["partial"] and [r["id"] for r in sample["runs"]] == plan["run_ids"][1:]
        post(client, ROOT, plan, 409)
    job = wait(client, post(client, ROOT, plan, 202)["id"])
    assert job.passes_check and job.revision == 3
    assert [p.baseline.revision for p in job.pairs] == [1, 3]
    assert all(p.candidate.revision is None for p in job.pairs)
    assert get(client, HEALTH)["total"] == 2


def test_failed_live_request_can_improve_and_missing_results_do_not_pass(client, settings):
    plan = setup_plan(client, "Retry an error.", "Success.")
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET status='failed' WHERE id=?", (plan["run_ids"][0],))
    sample = get(client, SOURCE)
    assert sample["runs"][1]["selectable"] and sample["runs"][1]["reasons"] == ["Execution failed"]
    job = wait(client, post(client, ROOT, plan, 202)["id"])
    assert job.improvements == 1 and job.passes_check
    assert job.pairs[0].output_changed is None
    with settings.connect() as db:
        db.execute(
            "UPDATE workflow_runs SET snapshot=? WHERE id=?",
            (" " * (512 * 1024 + 1), job.pairs[1].candidate.id),
        )
    result = wait(client, job.id)
    assert result.regressions == 1 and not result.passes_check
    assert result.pairs[1].candidate.reasons == ["Result too large to verify"]
    assert result.pairs[1].output_changed is None

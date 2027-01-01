"""Promotion checks must hold even for a client that skips the preflight UI."""

import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from aetheragents.studio import create_studio_app
from aetheragents.workspace import Identity, StudioSettings
from runefleet.client import LaunchDetail, LaunchIndex, LaunchPreflight, LaunchReview, LaunchRules

API = "/studio/api/"
ROOT = "launches"
TARGET = ROOT + "/notes"
RULES = TARGET + "/rules"
REVIEWS = TARGET + "/reviews"
DEPLOY = "deployments/notes"
HEALTH = "health/notes/policy"


@pytest.fixture
def settings(tmp_path):
    return StudioSettings(
        database=tmp_path / "launch.db",
        identities={
            "operator": Identity(workspace="east", user="Ava", role="operator"),
            "second": Identity(workspace="east", user="Sam", role="operator"),
            "same": Identity(workspace="east", user="Ava", role="approver"),
            "viewer": Identity(workspace="east", user="Bo", role="viewer"),
            "approver": Identity(workspace="east", user="Lee", role="approver"),
            "admin": Identity(workspace="east", user="Chris", role="admin"),
            "other": Identity(workspace="west", user="Sam", role="admin"),
        },
        redactions=("not-for-sharing",),
    )


@pytest.fixture
def client(settings):
    with TestClient(create_studio_app(settings=settings)) as http:
        yield http


def _key(**kwargs):
    return {"request_key": uuid4().hex, **kwargs}


def _send(client, path, body=None, role="operator", status=None):
    headers = {"Authorization": "Bearer " + role}
    if body is None:
        response = client.get(API + path, headers=headers)
    else:
        response = client.post(API + path, json=body, headers=headers)
    assert response.status_code == (status or (200 if body is None else 201)), response.text
    if response.is_success:
        assert response.headers["cache-control"] == "no-store"
    return response.json()


def _run(client, workflow_id=None, prompt="Check the pilot."):
    path = "runs" if workflow_id else DEPLOY + "/runs"
    body = _key(prompt=prompt)
    if workflow_id:
        body.update(workflow_id=workflow_id)
    key = _send(client, path, body, status=202)["id"]
    assert (
        client.get(
            API + "runs/" + key + "/events", headers={"Authorization": "Bearer viewer"}
        ).status_code
        == 200
    )
    return key


def _grade(client, flow, suite):
    run = _run(client, flow)
    report = _send(
        client,
        "test-reports",
        {"workflow_id": flow, "suite_id": suite, "suite_version": 1, "run_ids": [run]},
    )
    return report["id"], run


@pytest.fixture
def scenario(client):
    return _setup(client)


def _setup(client):
    current = _send(
        client,
        "blueprints",
        _key(
            definition={
                "name": "Pilot",
                "nodes": [{"id": "tasks", "name": "Tasks", "operation": "clean"}],
            }
        ),
    )
    candidate = _send(
        client,
        "blueprints",
        _key(
            blueprint_id=current["blueprint_id"],
            base_version=1,
            definition={
                "name": "Pilot improved",
                "nodes": [{"id": "tasks", "name": "Tasks", "operation": "checklist"}],
            },
        ),
    )
    suite = _send(
        client,
        "test-suites",
        {
            "blueprint_id": current["blueprint_id"],
            "name": "Pilot checks",
            "cases": [
                {
                    "name": "Preserve",
                    "prompt": "Check the pilot.",
                    "checks": [{"node": "tasks", "kind": "contains", "value": "pilot"}],
                }
            ],
        },
    )["id"]
    initial, _ = _grade(client, current["id"], suite)
    _send(client, DEPLOY, _key(action="promote", base_revision=0, report_id=initial))
    report, run = _grade(client, candidate["id"], suite)
    return {
        "report": report,
        "test": run,
        "suite": suite,
        "initial": initial,
        "flow": candidate["id"],
    }


def _flight(client, scenario, role="operator"):
    return LaunchPreflight.model_validate(
        _send(client, TARGET + "/preflight/" + scenario["report"], role=role)
    )


def _promote(scenario, **kwargs):
    return _key(action="promote", base_revision=1, report_id=scenario["report"], **kwargs)


def _rules(client, base=0, **kwargs):
    return LaunchRules.model_validate(
        _send(client, RULES, _key(base_version=base, **kwargs), "admin")
    )


def _request(client, scenario):
    flight = _flight(client, scenario)
    assert flight.can_request and flight.verdict == "review"
    return _key(report_id=scenario["report"], token=flight.token, note="Confirm this handoff")


def _approve(client, scenario):
    key = _send(client, REVIEWS, _request(client, scenario))["id"]
    _send(
        client, REVIEWS + "/" + key, _key(action="approve", note="Evidence inspected"), "approver"
    )
    assert _flight(client, scenario).can_promote
    return key


def _rehearse(client, scenario, *samples, policy=0):
    inputs = [_run(client, prompt=sample) for sample in samples]
    key = _send(
        client,
        "rehearsals",
        _key(
            endpoint="notes",
            name="Check output",
            candidate_id=scenario["flow"],
            expected_revision=1,
            policy_version=policy,
            run_ids=inputs,
        ),
        status=202,
    )["id"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        rehearsal = _send(client, "rehearsals/" + key)
        if rehearsal["verdict"] != "pending":
            return rehearsal
        time.sleep(0.04)
    pytest.fail("Rehearsal did not finish")


def _delete(client, run):
    assert (
        client.delete(API + "runs/" + run, headers={"Authorization": "Bearer admin"}).status_code
        == 200
    )


def test_read_only_preflight_and_impact(client, settings, scenario):
    first = _flight(client, scenario, "viewer")
    assert first.rules.version == 0 and first.verdict == "ready" and not first.can_promote
    assert [c.status for c in first.checks] == ["pass", "optional", "optional", "optional"]
    assert not first.schedules and first.expires_at > time.time()
    assert _flight(client, scenario).token == first.token
    scheduled = _send(
        client,
        "schedules",
        _key(
            endpoint="notes",
            expected_revision=1,
            name="Morning brief",
            prompt="Private prompt",
            start_at=time.time() + 3600,
        ),
    )
    with settings.connect() as db:
        count = db.execute("SELECT count(*) FROM studio_audit").fetchone()[0]
    plan = _flight(client, scenario)
    assert plan.can_promote and plan.token != first.token
    assert [s.id for s in plan.schedules] == [scheduled["id"]]
    assert "Private prompt" not in plan.model_dump_json()
    brief = _send(client, TARGET + "/preflight/" + scenario["report"] + "/brief")["html"]
    assert "Ready to promote" in brief and "Private prompt" not in brief and plan.token not in brief
    index = LaunchIndex.model_validate(_send(client, ROOT))
    assert index.endpoints[0].candidates == [plan.candidate]
    assert index.endpoints[0].deployment == plan.deployment
    assert not index.reviews and not index.partial
    with settings.connect() as db:
        assert db.execute("SELECT count(*) FROM studio_audit").fetchone()[0] == count
    _send(client, DEPLOY, _promote(scenario, launch_token=first.token), status=409)
    # A pre-0.15 client can still promote with all safeguards off.
    assert _send(client, DEPLOY, _promote(scenario))["revision"] == 2


def test_concurrent_review_is_independent_idempotent_and_consumed_once(client, settings, scenario):
    _rules(client, require_approval=True)
    body = _request(client, scenario)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: _send(client, REVIEWS, body), range(3)))
    assert results[0] == results[1] == results[2]
    review = LaunchReview.model_validate(results[0])
    assert review.status == "pending" and review.can_withdraw and not review.can_decide
    path = REVIEWS + "/" + review.id
    approval = _key(action="approve", note="Reviewed source and result.")
    for role in ("same", "operator", "viewer"):
        _send(client, path, approval, role, 403)
    _send(client, REVIEWS, body, "second", 409)
    _send(client, REVIEWS, dict(body, request_key=uuid4().hex), status=409)
    _send(client, DEPLOY, _promote(scenario), status=409)
    plan = _flight(client, scenario, "approver")
    assert plan.review.can_decide and not plan.can_promote and not plan.can_request
    assert _send(client, ROOT, role="approver")["reviews"][0]["can_decide"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        decisions = list(pool.map(lambda _: _send(client, path, approval, "approver"), range(2)))
    assert decisions[0] == decisions[1] and decisions[0]["status"] == "approved"
    _send(client, path, _key(action="reject", note="Too late"), "admin", 409)
    approved = _flight(client, scenario)
    assert approved.can_promote and approved.deployment.revision == 1
    _send(client, DEPLOY, _promote(scenario, launch_token=plan.token), status=409)
    promotion = _promote(scenario, launch_token=approved.token)
    assert _send(client, DEPLOY, promotion)["revision"] == 2
    assert _send(client, DEPLOY, promotion)["revision"] == 2
    detail = LaunchDetail.model_validate(_send(client, TARGET))
    assert detail.reviews[0].status == "applied" and detail.reviews[0].applied_revision == 2
    assert [d.revision for d in detail.history] == [2, 1]
    assert _send(client, path, approval, "approver")["status"] == "applied"
    _send(client, DEPLOY, _key(action="pause", base_revision=2))
    rolled = _send(client, DEPLOY, _key(action="rollback", base_revision=3, target_revision=1))
    assert rolled["paused"] and rolled["report_id"] == scenario["initial"]
    _send(client, DEPLOY, _key(action="resume", base_revision=4))
    _send(
        client,
        DEPLOY,
        _key(action="promote", base_revision=5, report_id=scenario["report"]),
        status=409,
    )
    assert _flight(client, scenario).can_request
    with settings.connect() as db:
        rows = db.execute(
            "SELECT action,subject FROM studio_audit WHERE action LIKE 'launch.%' ORDER BY id"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("launch.rules", "notes@1"),
            ("launch.request", "notes@1/" + scenario["report"]),
            ("launch.approve", "notes@1/" + scenario["report"]),
        ]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_workspace_redaction_versioning_and_review_lifecycle(client, scenario, settings):
    assert client.get(API + ROOT).status_code == 401
    assert _send(client, ROOT, role="other") == {"endpoints": [], "reviews": [], "partial": False}
    for path in (
        TARGET,
        TARGET + "/preflight/" + scenario["report"],
        TARGET + "/preflight/" + scenario["report"] + "/brief",
    ):
        _send(client, path, role="other", status=404)
    _send(client, TARGET + "/preflight/" + uuid4().hex, status=404)
    _send(client, TARGET + "/preflight/invalid", status=422)
    before = _flight(client, scenario)
    change = _key(base_version=0, require_approval=True)
    for role in ("operator", "approver", "viewer"):
        _send(client, RULES, change, role, 403)
    for extras in (
        {"min_samples": 11},
        {"max_age_hours": 0},
        {"unknown": False},
        {"require_approval": 1},
    ):
        _send(client, RULES, dict(change, **extras), "admin", 422)
    rule = _send(client, RULES, change, "admin")
    assert rule["version"] == 1 and rule["author"] == "Chris"
    assert _send(client, RULES, change, "admin") == rule
    _send(client, RULES, dict(change, require_approval=False), "admin", 409)
    _send(client, RULES, _key(base_version=0, require_rehearsal=True), "admin", 409)
    _send(client, RULES, _key(base_version=1, require_approval=True), "admin", 409)

    body = _request(client, scenario)
    _send(client, REVIEWS, dict(body, token=before.token), status=409)
    for note in (" ", "not-for-sharing", "x" * 501):
        _send(client, REVIEWS, dict(body, note=note), status=422)
    _send(client, REVIEWS, body, "viewer", 403)
    _send(client, REVIEWS, body, "approver", 403)
    review = _send(client, REVIEWS, body)
    path = REVIEWS + "/" + review["id"]
    withdraw = _key(action="withdraw", note="Wrong version.")
    _send(client, path, withdraw, "other", 404)
    _send(client, path, withdraw, "second", 403)
    _send(client, path, withdraw, "approver", 403)
    assert _send(client, path, withdraw)["status"] == "withdrawn"
    _send(client, REVIEWS, dict(body, request_key=uuid4().hex), status=409)
    new = _send(client, REVIEWS, _request(client, scenario))
    path = REVIEWS + "/" + new["id"]
    _send(client, path, _key(action="reject", note="not-for-sharing"), "approver", 422)
    rejected = _send(client, path, _key(action="reject", note="Needs changes"), "approver")
    assert rejected["status"] == "rejected" and _flight(client, scenario).can_request
    _send(client, DEPLOY, _promote(scenario), status=409)
    settings.redactions += ("Confirm", "Needs", "Pilot", "Ava")
    output = client.get(API + TARGET, headers={"Authorization": "Bearer viewer"}).text
    for secret in ("Confirm", "Needs", "Pilot", "Ava", body["request_key"]):
        assert secret not in output
    assert "[redacted]" in output
    replay = _send(client, REVIEWS, body)
    assert replay["status"] == "withdrawn" and "[redacted]" in replay["request_note"]


def test_rehearsal_enforcement_and_stale_policy(client, scenario):
    _rules(client, require_rehearsal=True, min_samples=2, require_approval=True)
    first = _flight(client, scenario)
    assert first.verdict == "blocked" and first.rehearsal is None and not first.can_request
    _send(client, DEPLOY, _promote(scenario), status=409)
    sample = _rehearse(client, scenario, "Trial")
    one = _flight(client, scenario)
    assert one.rehearsal.id == sample["id"] and one.rehearsal.verdict == "pass"
    assert one.verdict == "blocked" and "at least 2" in one.checks[1].message
    assert "pairs" not in one.model_dump_json() and "Trial" not in one.model_dump_json()
    two = _rehearse(client, scenario, "First", "Second")
    approved = _approve(client, scenario)
    ready = _flight(client, scenario)
    assert ready.review.rehearsal_id == two["id"]
    assert ready.review.id == approved and ready.policy_version == 0
    _send(client, HEALTH, {"base_version": 0, "forbidden_text": "[ ]"})
    changed = _flight(client, scenario)
    assert changed.verdict == "blocked" and changed.rehearsal.stale and changed.policy_version == 1
    assert changed.review.status == "stale"
    _send(client, DEPLOY, _promote(scenario), status=409)
    hold = _rehearse(client, scenario, "A", "B", policy=1)
    latest = _flight(client, scenario)
    assert hold["verdict"] == "hold"
    assert (
        latest.verdict == "blocked" and not latest.can_request and latest.rehearsal.id == hold["id"]
    )
    _send(client, DEPLOY, _promote(scenario), status=409)


def test_latest_expired_attempt_cannot_reveal_a_prior_pass(client, scenario):
    _rules(client, require_rehearsal=True, require_approval=True)
    _rehearse(client, scenario, "Summary A")
    _approve(client, scenario)
    new = _rehearse(client, scenario, "Summary B")
    replay = _flight(client, scenario)
    assert replay.review.status == "stale" and replay.can_request
    _send(client, DEPLOY, _promote(scenario), status=409)
    _approve(client, scenario)
    pair = new["pairs"][0]
    _delete(client, pair["candidate"]["id"])
    partial = _flight(client, scenario)
    assert partial.verdict == "blocked" and partial.rehearsal.status == "expired"
    assert partial.review.status == "stale"
    _delete(client, pair["baseline"]["id"])
    expired = _flight(client, scenario)
    assert expired.rehearsal is None and expired.verdict == "blocked"
    assert expired.review.status == "stale" and not expired.can_request
    assert all(r["status"] == "stale" for r in _send(client, TARGET)["reviews"])
    _send(client, DEPLOY, _promote(scenario), status=409)


def test_latest_report_supersedes_approval_even_if_deleted(client, scenario):
    _rules(client, require_approval=True)
    _approve(client, scenario)
    newer, run = _grade(client, scenario["flow"], scenario["suite"])
    old = _flight(client, scenario)
    assert old.verdict == "blocked" and "newer" in old.checks[0].message
    next_plan = _flight(client, dict(scenario, report=newer))
    assert next_plan.can_request and next_plan.review is None
    _send(client, DEPLOY, _promote(scenario), status=409)
    _send(client, DEPLOY, _promote(dict(scenario, report=newer)), status=409)
    _delete(client, run)
    assert _flight(client, scenario).review.status == "stale"
    _send(client, DEPLOY, _promote(scenario), status=409)
    _delete(client, scenario["test"])
    _send(client, TARGET + "/preflight/" + scenario["report"], status=404)
    detail = _send(client, TARGET)
    assert not detail["candidates"] and detail["reviews"][0]["status"] == "stale"


def test_rule_or_revision_change_stales_pending_reviews(client, scenario):
    _rules(client, require_approval=True)
    pending = _send(client, REVIEWS, _request(client, scenario))
    _rules(client, 1, require_approval=True, max_age_hours=24)
    assert _flight(client, scenario).review.status == "stale"
    _send(
        client,
        REVIEWS + "/" + pending["id"],
        _key(action="approve", note="Stale."),
        "approver",
        409,
    )
    _approve(client, scenario)
    _send(client, DEPLOY, _key(action="pause", base_revision=1))
    paused = _flight(client, scenario)
    assert paused.deployment.paused and paused.can_request and paused.review.status == "stale"
    _send(
        client,
        DEPLOY,
        _key(action="promote", base_revision=2, report_id=scenario["report"]),
        status=409,
    )
    _rules(client, 2)
    detail = _send(client, TARGET)
    assert [r["version"] for r in detail["rules_history"]] == [3, 2, 1]
    promoted = _send(
        client, DEPLOY, _key(action="promote", base_revision=2, report_id=scenario["report"])
    )
    assert promoted["paused"] and promoted["revision"] == 3


@pytest.mark.parametrize("source", ["test", "rehearsal"])
def test_age_is_measured_from_underlying_candidate_executions(client, settings, scenario, source):
    _rules(client, require_rehearsal=True, max_age_hours=1, require_approval=True)
    rehearsal = _rehearse(client, scenario, "Keep the historical baseline")
    pair = rehearsal["pairs"][0]
    cutoff = time.time() - 7200
    with settings.connect() as db:
        db.execute(
            "UPDATE workflow_runs SET finished=? WHERE id=?", (cutoff, pair["baseline"]["id"])
        )
    _approve(client, scenario)
    key = scenario["test"] if source == "test" else pair["candidate"]["id"]
    with settings.connect() as db:
        db.execute("UPDATE workflow_runs SET finished=? WHERE id=?", (cutoff, key))
    expired = _flight(client, scenario)
    assert expired.expires_at == cutoff + 3600 and expired.verdict == "blocked"
    assert expired.review.status == "stale" and expired.checks[2].status == "hold"
    assert source in expired.checks[2].message
    _send(client, DEPLOY, _promote(scenario), status=409)


def test_restart_preserves_protected_endpoint_and_review(settings):
    with TestClient(create_studio_app(settings=settings)) as client:
        data = _setup(client)
        _rules(client, require_approval=True)
        request = _request(client, data)
        review = _send(client, REVIEWS, request)
    with TestClient(create_studio_app(settings=settings)) as client:
        assert _send(client, REVIEWS, request) == review
        _send(client, DEPLOY, _promote(data), status=409)
        _send(
            client,
            REVIEWS + "/" + review["id"],
            _key(action="approve", note="Rechecked"),
            "approver",
        )
        assert _send(client, DEPLOY, _promote(data))["revision"] == 2


def test_review_without_a_rehearsal_cannot_reappear_after_an_advisory_retry(client, scenario):
    _rules(client, require_approval=True)
    _approve(client, scenario)
    job = _rehearse(client, scenario, "Unseen before approval")
    for side in ("baseline", "candidate"):
        _delete(client, job["pairs"][0][side]["id"])
    plan = _flight(client, scenario)
    assert plan.rehearsal is None and plan.review.status == "stale"
    assert plan.can_request
    _send(client, DEPLOY, _promote(scenario), status=409)


def test_preflight_diagnoses_unavailable_engine_changed_suite_and_failed_case(
    client, scenario, monkeypatch
):
    with monkeypatch.context() as changed:
        changed.setattr("aetheragents.blueprint_api.ENGINE_REVISION", "next")
        plan = _flight(client, scenario)
        assert plan.verdict == "blocked" and "engine changed" in plan.checks[0].message
        _send(client, DEPLOY, _promote(scenario), status=409)
    plan = _flight(client, scenario)
    cases = [
        {
            "name": "Strict",
            "prompt": "Check the pilot.",
            "checks": [{"node": "tasks", "kind": "contains", "value": "Release approved"}],
        }
    ]
    suite = {"name": "Strict suite", "blueprint_id": plan.candidate.blueprint_id, "cases": cases}
    other = _send(client, "test-suites", suite)
    wrong, _ = _grade(client, scenario["flow"], other["id"])
    _send(client, TARGET + "/preflight/" + wrong, status=404)
    _send(client, "test-suites", dict(suite, suite_id=scenario["suite"], base_version=1))
    failed = _send(
        client,
        "test-reports",
        {
            "workflow_id": scenario["flow"],
            "suite_id": scenario["suite"],
            "suite_version": 2,
            "run_ids": [scenario["test"]],
        },
    )
    old = _flight(client, scenario)
    assert old.verdict == "blocked" and "suite changed" in old.checks[0].message
    latest = _flight(client, dict(scenario, report=failed["id"]))
    assert latest.verdict == "blocked" and "failed" in latest.checks[0].message
    assert latest.candidate.passed == 0 and not latest.can_promote
    assert not _send(client, TARGET)["candidates"]


def test_failed_promotion_rolls_back_review_consumption(client, settings, scenario, monkeypatch):
    from aetheragents.runstore import RunConflict

    _rules(client, require_approval=True)
    _approve(client, scenario)
    change = _promote(scenario)
    with monkeypatch.context() as broken:

        def unavailable(*args):
            raise RunConflict("Audit journal unavailable.")

        broken.setattr(settings, "audit", unavailable)
        _send(client, DEPLOY, change, status=409)
    plan = _flight(client, scenario)
    assert plan.can_promote and plan.review.status == "approved" and plan.deployment.revision == 1
    assert _send(client, DEPLOY, change)["revision"] == 2
    assert _send(client, TARGET)["reviews"][0]["status"] == "applied"

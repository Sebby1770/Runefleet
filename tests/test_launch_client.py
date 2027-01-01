"""Launch checks, review actions and activity against a real Studio server."""

import json

import pytest

from runefleet.cli import main
from runefleet.client import FleetClient, FleetError
from runefleet.launch import render_brief

ENDPOINT = "weekly-digest"


def test_launch_client_rejects_invalid_paths():
    fleet = FleetClient()
    with pytest.raises(ValueError):
        fleet.launch("../other")
    with pytest.raises(ValueError):
        fleet.preflight(ENDPOINT, "../other")
    with pytest.raises(ValueError):
        fleet.decide_launch(ENDPOINT, "wrong", "approve", note="Pass", request_key="yes")


def test_launch_checks_review_and_activity(demo_url, tmp_path, capsys):
    fleet = FleetClient(demo_url)
    index = fleet.launches()
    target = fleet.launch(ENDPOINT)
    assert index.endpoints[0].rules == target.rules
    assert target.rules.require_rehearsal and target.rules.min_samples == 8
    reports = {item.workflow_version: item.report_id for item in target.candidates}
    held = fleet.preflight(ENDPOINT, reports[4])
    ready = fleet.preflight(ENDPOINT, reports[5])
    assert not held.can_promote and ready.can_promote
    assert held.verdict == "blocked" and ready.verdict == "ready"
    assert held.rehearsal.regressions == 2 and len(ready.schedules) == 4
    assert ready.token not in repr(ready)
    unsafe = held.candidate.model_copy(update={"workflow_name": "<script>unsafe</script>"})
    html = render_brief(held.model_copy(update={"candidate": unsafe}))
    assert "&lt;script&gt;" in html and "<script>" not in html and "default-src 'none'" in html
    brief = tmp_path / "decision.html"
    cli = ["--url", demo_url, "--html", str(brief), "--check", "--json"]
    for plan, code in [(held, 3), (ready, 0)]:
        assert main(["launch", ENDPOINT, plan.candidate.report_id, *cli]) == code
        data = capsys.readouterr().out
        assert json.loads(data)["verdict"] == plan.verdict
        snapshot = brief.read_text(encoding="utf-8")
        assert plan.token not in snapshot + data and "requested_by" not in data
        assert plan.candidate.report_id in snapshot

    params = {"base_revision": target.deployment.revision, "report_id": reports[5]}
    with pytest.raises(FleetError) as denied:
        fleet.change(
            ENDPOINT,
            "promote",
            report_id=reports[4],
            base_revision=target.deployment.revision,
            request_key="force",
        )
    assert denied.value.status == 409
    rules = fleet.set_launch_rules(
        ENDPOINT, base_version=target.rules.version, request_key="gate", require_approval=True
    )
    review = fleet.preflight(ENDPOINT, reports[5])
    assert review.verdict == "review" and review.can_request and not review.can_promote
    note = "Internal discussion about version five"
    request = fleet.request_launch_review(review, note=note, request_key="propose")
    assert request.can_withdraw and not request.can_decide
    assert main(["launch", ENDPOINT, reports[5], *cli]) == 3
    assert note not in brief.read_text(encoding="utf-8") + capsys.readouterr().out
    with pytest.raises(FleetError) as self_review:
        fleet.decide_launch(ENDPOINT, request.id, "approve", note="Pass", request_key="mine")
    assert self_review.value.status in {403, 409}
    closed = fleet.decide_launch(
        ENDPOINT, request.id, "withdraw", note="Hold", request_key="retract"
    )
    assert closed.status == "withdrawn"
    fleet.set_launch_rules(ENDPOINT, base_version=rules.version, request_key="reset")
    with pytest.raises(FleetError) as stale:
        fleet.change(ENDPOINT, "promote", **params, launch_token=ready.token, request_key="old")
    assert stale.value.status == 409
    fresh = fleet.preflight(ENDPOINT, reports[5])
    deployed = fleet.change(
        ENDPOINT, "promote", **params, launch_token=fresh.token, request_key="promote"
    )
    assert deployed.workflow_version == 5
    assert main(["activity", "--url", demo_url, "--limit", "150", "--json"]) == 0
    feed = capsys.readouterr().out
    result = json.loads(feed)
    assert note not in feed
    assert len({entry["id"] for entry in result["events"]}) == result["total"] > 100
    assert not result["more"]
    first = fleet.activity(endpoint=ENDPOINT, limit=2)
    second = fleet.activity(endpoint=ENDPOINT, limit=2, as_of=first.as_of, before=first.next_before)
    assert first.total == second.total and first.events[-1].id > second.events[0].id
    assert all(entry.endpoint == ENDPOINT for entry in first.events + second.events)

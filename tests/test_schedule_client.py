"""Schedule and rehearsal clients against fresh loopback Studio demos."""

import json
import socket
import threading
import time

import pytest

from runefleet.client import FleetClient, FleetError, Schedule, SchedulePreview, ScheduleRun


def test_schedule_client_rejects_unsafe_inputs():
    client = FleetClient()
    with pytest.raises(ValueError):
        client.schedule("abc/../../other")
    with pytest.raises(ValueError):
        client.change_schedule("a" * 32, "pause", base_version=1, request_key="bad key")
    with pytest.raises(ValueError):
        client.create_schedule("daily", "Notes", name="Check", expected_revision=1, request_key="")


@pytest.fixture
def demo_url(tmp_path):
    pytest.importorskip("fastapi")
    uvicorn = pytest.importorskip("uvicorn")
    from runefleet.demo import _seed
    from runefleet.studio import create_studio_app
    from runefleet.workspace import StudioSettings

    app = create_studio_app(settings=StudioSettings(database=tmp_path / "schedules.db"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, loop="asyncio", ws="none", log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < until
                time.sleep(0.01)
            _seed(port)
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def test_schedule_client_lifecycle(demo_url):
    fleet = FleetClient(demo_url)
    endpoint = fleet.deployment("weekly-digest").deployment
    plan = {
        "endpoint": endpoint.name,
        "prompt": "Review the customer report.",
        "name": "Regular review",
        "expected_revision": endpoint.revision,
        "interval_seconds": 3600,
        "max_runs": 2,
    }
    preview = fleet.preview_schedule(**plan)
    assert isinstance(preview, SchedulePreview) and not preview.requires_agents
    assert preview.preview == [preview.server_time, preview.server_time + 3600]
    schedule = fleet.create_schedule(**plan, request_key="new-review")
    assert isinstance(schedule, Schedule) and schedule.prompt not in repr(schedule)
    assert schedule.id in {s.id for s in fleet.schedules().schedules}
    until = time.monotonic() + 10
    while not (current := fleet.schedule(schedule.id)).occurrences:
        assert time.monotonic() < until
        time.sleep(0.05)
    sent = current.occurrences[0]
    assert isinstance(sent, ScheduleRun) and sent.revision == endpoint.revision
    assert fleet.wait_run(sent.run_id).status == "completed"
    paused = fleet.change_schedule(
        current.id, "pause", base_version=current.version, request_key="pause-review"
    )
    assert paused.status == "paused" and paused.dispatched == 1
    assert fleet.create_schedule(**plan, request_key="new-review") == paused
    with pytest.raises(FleetError) as conflict:
        fleet.change_schedule(current.id, "stop", base_version=current.version, request_key="stale")
    assert conflict.value.status == 409
    changed = fleet.change_schedule(
        current.id,
        "rebind",
        base_version=paused.version,
        expected_revision=endpoint.revision,
        request_key="bind-review",
    )
    stopped = fleet.change_schedule(
        current.id, "stop", base_version=changed.version, request_key="stop-review"
    )
    assert stopped.status == "stopped" and stopped.preview == []


def test_rehearsal_client_and_cli(demo_url, tmp_path, capsys):
    from runefleet.cli import main
    from runefleet.rehearsal import render_brief

    fleet = FleetClient(demo_url)
    endpoint = "weekly-digest"
    source = fleet.rehearsal_source(endpoint)
    assert source.policy.version == 1 and len(source.runs) == 13
    assert source.runs[0].prompt not in repr(source)
    jobs = fleet.rehearsals(endpoint=endpoint)
    assert len(jobs.rehearsals) == 2 and not jobs.partial
    fixed, broken = jobs.rehearsals
    assert fixed.passes_check and broken.regressions == 2
    assert fleet.rehearsals(candidate_id=broken.candidate_id).rehearsals == [broken]
    assert fleet.rehearsals(limit=1).partial

    preview = fleet.preview_policy(endpoint, base_version=1, forbidden_text="review")
    assert preview.current.passed == 11 and preview.cleared == 2 and preview.new_breaches > 0
    assert preview.draft.passed == 13 - preview.new_breaches
    assert sum(r.change == "cleared" for r in preview.runs) == preview.cleared
    assert fleet.endpoint_health(endpoint).policy == source.policy

    plan = dict(
        name="Read <script>meeting</script>",
        expected_revision=source.revision,
        policy_version=source.policy.version,
        request_key="week-one",
    )
    selected = [next(row.id for row in source.runs if row.verdict == "pass")]
    job = fleet.submit_rehearsal(endpoint, fixed.candidate_id, selected, **plan)
    assert fleet.submit_rehearsal(endpoint, fixed.candidate_id, selected, **plan).id == job.id
    result = fleet.wait_rehearsal(job.id)
    assert fleet.cancel_rehearsal(job.id) == result
    assert result.passes_check and result.pairs[0].baseline.id == selected[0]
    prompt = result.pairs[0].prompt
    assert prompt and prompt not in repr(result)
    out = tmp_path / "summary.html"
    args = ["--url", demo_url, "--wait", "10", "--check", "--json", "--html", str(out)]
    assert main(["rehearsal", job.id, *args]) == 0
    text = capsys.readouterr().out
    html = out.read_text(encoding="utf-8")
    assert html == render_brief(result)
    assert "<script>" not in html and "&lt;script&gt;" in html and "default-src 'none'" in html
    assert prompt not in html + text and selected[0] not in html + text
    assert "outputs" not in json.loads(text)["pairs"][0]["candidate"]
    assert main(["rehearsal", broken.id, *args]) == 3
    assert json.loads(capsys.readouterr().out)["regressions"] == 2

    # A pinned pass remains historical evidence after a monitoring edit.
    fleet.set_policy(endpoint, base_version=1, forbidden_text="review")
    assert main(["rehearsal", job.id, *args]) == 3
    old = json.loads(capsys.readouterr().out)
    assert old["stale"] and old["verdict"] == "pass" and not old["passes_check"]
    assert "Recheck required" in out.read_text(encoding="utf-8")
    assert fleet.deployment(endpoint).deployment.revision == source.revision


def test_rehearsal_client_rejects_ambiguous_selection():
    client = FleetClient()
    for selection in [[], ["a", "a"], "123", ["x"] * 11]:
        with pytest.raises(ValueError):
            client.submit_rehearsal(
                "example",
                "test",
                selection,
                name="Test",
                expected_revision=1,
                policy_version=1,
                request_key="test",
            )
    with pytest.raises(ValueError):
        client.rehearsal_source("../source")
    with pytest.raises(ValueError):
        client.rehearsals(limit=31)

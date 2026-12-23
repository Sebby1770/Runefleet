"""Typed schedule methods against a fresh local Studio and its offline demo endpoint."""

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
def fleet(tmp_path):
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
            yield FleetClient(f"http://127.0.0.1:{port}")
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def test_schedule_client_lifecycle(fleet):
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

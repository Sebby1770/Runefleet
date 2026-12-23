"""The typed client talks to a real, isolated Studio over a loopback socket."""

import asyncio
import socket
import threading
import time

import pytest

from runefleet.client import FleetClient, FleetError


def test_client_limits_destinations_and_inputs():
    for url in (
        "http://remote.example",
        "http://localhost.example",
        "http://127.0.0.1@remote.example",
        "http://192.168.2.1",
        "https://user:secret@studio.example",
        "https://studio.example/#login",
        "https://studio.example/?token=secret",
        "https://studio.example/../tools",
        "file:///etc",
        "http://localhost/\n",
    ):
        with pytest.raises(ValueError):
            FleetClient(url, token="private")
    for url in ("https://studio.example/project/", "http://[::1]:8000", "http://localhost"):
        assert "private" not in repr(FleetClient(url, token="private"))
    for value in ("", "bad token", "a\rb", "a\nb"):
        with pytest.raises(ValueError):
            FleetClient(token=value)
    for bad_timeout in (0, -1, float("inf"), float("nan"), True):
        with pytest.raises(ValueError):
            FleetClient(timeout=bad_timeout)
        with pytest.raises(ValueError):
            FleetClient().wait_batch("a" * 32, timeout=bad_timeout)
    client = FleetClient()
    with pytest.raises(ValueError):
        client.submit("plan/../secret", "example", request_key="valid")
    with pytest.raises(ValueError):
        client.submit("plan", "example", request_key="contains whitespace")
    with pytest.raises(ValueError):
        client.batch("1/../../secrets")
    with pytest.raises(ValueError):
        client.submit_batch("v1", "single text", name="demo", request_key="one")


@pytest.fixture(scope="module")
def studio(tmp_path_factory):
    pytest.importorskip("fastapi")
    uvicorn = pytest.importorskip("uvicorn")
    from fastapi.responses import RedirectResponse

    from runefleet.studio import create_studio_app
    from runefleet.workspace import Identity, StudioSettings

    settings = StudioSettings(
        database=tmp_path_factory.mktemp("client") / "studio.db",
        identities={
            "editor": Identity(user="Maya", workspace="ops", role="operator"),
            "reader": Identity(user="Ty", workspace="ops", role="viewer"),
        },
    )
    app = create_studio_app(settings=settings)

    @app.get("/redirect/studio/api/deployments")
    def redirect():
        return RedirectResponse("/studio/api/deployments")

    @app.get("/broken/studio/api/deployments")
    def malformed():
        return {"secret": "private-payload"}

    @app.get("/slow/studio/api/deployments")
    async def slow():
        await asyncio.sleep(0.3)
        return {}

    @app.get("/prefix/studio/api/deployments")
    def prefixed():
        return {"deployments": [], "candidates": []}

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, loop="asyncio", ws="none", log_level="error")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < until
                time.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def test_network_errors_and_mount_prefix(studio):
    assert not FleetClient(studio + "/prefix/").deployments().deployments
    with pytest.raises(FleetError) as redirect:
        FleetClient(studio + "/redirect", token="editor").deployments()
    assert redirect.value.status == 307
    with pytest.raises(FleetError) as malformed:
        FleetClient(studio + "/broken").deployments()
    assert "private-payload" not in str(malformed.value)
    with pytest.raises(TimeoutError):
        FleetClient(studio + "/slow", timeout=0.05).deployments()
    with pytest.raises(FleetError) as missing:
        FleetClient(studio).batches()
    assert missing.value.status == 401
    with pytest.raises(FleetError) as forbidden:
        FleetClient(studio, token="reader").submit("notes", "ship it", request_key="read")
    assert forbidden.value.status == 403


def test_batch_report_promotion_and_rollback(studio):
    httpx = pytest.importorskip("httpx")
    fleet = FleetClient(studio, token="editor")

    def post(path, body):
        response = httpx.post(
            f"{studio}/studio/api/{path}",
            headers={"Authorization": "Bearer editor"},
            json=body,
            trust_env=False,
        )
        response.raise_for_status()
        return response.json()

    def publish(operation, **previous):
        return post(
            "blueprints",
            {
                "definition": {
                    "name": "Handovers",
                    "nodes": [{"id": "tasks", "name": "Tasks", "operation": operation}],
                },
                "request_key": operation,
                **previous,
            },
        )

    first = publish("clean")
    suite = post(
        "test-suites",
        {
            "name": "Acceptance",
            "blueprint_id": first["blueprint_id"],
            "cases": [
                {
                    "name": "Owner",
                    "prompt": "Maya will review.",
                    "checks": [{"kind": "contains", "node": "tasks", "value": "Maya"}],
                }
            ],
        },
    )

    def promote(workflow, base):
        prompts = ["Maya will review.", "  Kai   will deploy."]
        key = f"check-{base}"
        batch = fleet.submit_batch(workflow["id"], prompts, name="Pilot", request_key=key)
        retry = fleet.submit_batch(workflow["id"], prompts, name="Pilot", request_key=key)
        assert batch.id == retry.id
        final = fleet.wait_batch(batch.id, timeout=10)
        assert final.done and final.completed == 2 and final.output_ids == ["tasks"]
        assert [row.prompt for row in final.rows] == prompts
        assert final.rows[0].outputs["tasks"].endswith(prompts[0])
        assert fleet.batch(batch.id) == fleet.cancel_batch(batch.id) == final
        assert fleet.batches().batches[0].id == batch.id
        report = post(
            "test-reports",
            {
                "suite_id": suite["id"],
                "suite_version": suite["version"],
                "workflow_id": workflow["id"],
                "run_ids": [final.rows[0].run_id],
            },
        )
        assert report["id"] in {c.report_id for c in fleet.deployments().candidates}
        return fleet.change(
            "notes", "promote", report_id=report["id"], base_revision=base, request_key=f"v-{base}"
        )

    revision = promote(first, 0)
    assert revision.revision == 1 and not revision.paused
    run = fleet.submit("notes", "Send   updates.", request_key="try", expected_revision=1)
    assert run.deployment_revision == 1 and run.deployment == "notes"
    result = fleet.wait_run(run.id, timeout=10)
    assert result.done and result.outputs == {"tasks": "Send updates."}
    assert fleet.cancel_run(run.id) == fleet.run(run.id) == result
    second = publish("checklist", blueprint_id=first["blueprint_id"], base_version=1)
    assert promote(second, 1).revision == 2
    assert fleet.submit("notes", "Send   updates.", request_key="try").id == run.id
    with pytest.raises(FleetError) as stale:
        fleet.submit("notes", "Send updates.", request_key="new", expected_revision=1)
    assert stale.value.status == 409
    paused = fleet.change("notes", "pause", base_revision=2, request_key="pause")
    assert paused.paused
    rollback = fleet.change(
        "notes", "rollback", target_revision=1, base_revision=3, request_key="restore"
    )
    assert rollback.paused and rollback.workflow_id == first["id"]
    active = fleet.change("notes", "resume", base_revision=4, request_key="resume")
    detail = fleet.deployment("notes")
    assert detail.deployment == active and len(detail.history) == 5
    assert detail.runs[0].id == run.id

    # Only the direct deployment request contributes to production monitoring.
    assert fleet.health().endpoints[0].recent_verdicts == ["pass"]
    policy = fleet.set_policy("notes", base_version=0, required_text="Thursday")
    assert policy.version == 1 and "Thursday" not in repr(policy)
    incident = fleet.endpoint_health("notes").incident
    assert incident.count == 1 and incident.latest_run_id == run.id
    ack = fleet.triage("notes", "acknowledge", token=incident.token, note="Reviewing dates")
    assert ack.author == "Maya" and "Reviewing dates" not in repr(ack)
    reviewed = fleet.endpoint_health("notes")
    assert reviewed.incident.status == "acknowledged" and reviewed.history == [ack]
    fleet.triage("notes", "resolve", token=reviewed.incident.token, note="No deadline required")
    assert fleet.endpoint_health("notes").incident is None

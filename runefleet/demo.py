"""Launch an isolated Studio populated through its real HTTP API."""

from __future__ import annotations

import argparse
import json
import socket
import threading
import time
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .client import FleetClient

_ENDPOINT = "weekly-digest"
_CASES = [
    {
        "name": "Keep the deadline",
        "prompt": "Maya will ship the guide by Thursday. Luca will schedule the demo.",
        "checks": [
            {"node": "actions", "kind": "contains", "value": "Thursday"},
            {"node": "digest", "kind": "contains", "value": "Luca"},
        ],
    },
    {
        "name": "Remove duplicates",
        "prompt": "Review the pilot.\nReview the pilot.",
        "checks": [{"node": "actions", "kind": "equals", "value": "- [ ] Review the pilot."}],
    },
    {
        "name": "Count recurring topics",
        "prompt": "The pilot starts Monday. Pilot owners will share the pilot plan.",
        "checks": [
            {"node": "topics", "kind": "contains", "value": "pilot × 3"},
            {"node": "digest", "kind": "nonempty"},
        ],
    },
]


def _definition(version: int) -> dict[str, Any]:
    return {
        "name": "Meeting digest",
        "description": "Turn meeting notes into a brief, a checklist and key topics.",
        "prompt": "Maya will book the team demo. Luca will review the pilot. Maya will book the team demo.",
        "nodes": [
            {"id": "notes", "name": "Notes", "operation": "clean"},
            {"id": "summary", "name": "Summary", "operation": "brief", "depends_on": ["notes"]},
            {
                "id": "actions",
                "name": "Action list",
                "operation": "clean" if version == 2 else "checklist",
                "depends_on": ["notes"],
            },
            {
                "id": "topics",
                "name": "Key topics",
                "operation": "keywords",
                "depends_on": ["notes"],
            },
            {
                "id": "digest",
                "name": "Digest",
                "operation": "brief" if version == 4 else "combine",
                "depends_on": (
                    ["actions", "summary", "topics"]
                    if version == 5
                    else ["summary", "actions", "topics"]
                ),
                "description": "Confirm the deadlines with each owner."
                if version in (3, 5)
                else "",
            },
        ],
    }


def _seed(port: int) -> dict[str, str]:
    def post(path: str, **data: Any) -> dict[str, Any]:
        connection = HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            connection.request(
                "POST",
                "/studio/api/" + path,
                json.dumps(data),
                {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            if response.status != 201:
                raise RuntimeError(f"Could not prepare {path} (HTTP {response.status}).")
            return json.load(response)
        finally:
            connection.close()

    client = FleetClient(f"http://127.0.0.1:{port}", timeout=30)
    blueprint_id = baseline = None
    suite: dict[str, Any] = {}
    links = {"Endpoint": "deployments/" + _ENDPOINT}
    revision = 0
    versions: dict[int, str] = {}
    for version in (1, 2, 3, 4, 5):
        flow = post(
            "blueprints",
            definition=_definition(version),
            blueprint_id=blueprint_id,
            base_version=version - 1,
            request_key=f"publish-{version}",
        )
        blueprint_id = flow["blueprint_id"]
        versions[version] = flow["id"]
        if not suite:
            suite = post(
                "test-suites", blueprint_id=blueprint_id, name="Meeting essentials", cases=_CASES
            )
        batch = client.submit_batch(
            flow["id"],
            [case["prompt"] for case in suite["cases"]],
            name=f"Meeting notes · v{version}",
            request_key=f"batch-{version}",
        )
        complete = client.wait_batch(batch.id)
        report = post(
            "test-reports",
            workflow_id=flow["id"],
            suite_id=suite["id"],
            suite_version=suite["version"],
            run_ids=[row.run_id for row in complete.rows],
            baseline_id=baseline,
        )
        baseline = report["id"]
        if report["failed"] != (1 if version == 2 else 0):
            raise RuntimeError(f"Unexpected test result for v{version}.")
        if version == 2:
            links["Regression"] = "tests/report/" + report["id"]
            continue
        # Two candidates pass the suite. Rehearse both before choosing either one.
        if version in (4, 5):
            links[f"v{version} test report"] = "tests/report/" + report["id"]
            continue
        deployment = client.change(
            _ENDPOINT,
            "promote",
            base_revision=revision,
            report_id=baseline,
            request_key=f"deploy-{version}",
        )
        revision = deployment.revision
        run = client.submit(
            _ENDPOINT,
            flow["prompt"],
            request_key=f"dispatch-{version}",
            expected_revision=revision,
        )
        if client.wait_run(run.id).status != "completed":
            raise RuntimeError("Example endpoint did not complete.")
        links["Passing report"] = "tests/report/" + report["id"]
        links["Batch results"] = "batches/" + batch.id
    for previous, proposed, repeats, name in [
        (1, 2, 1, "Checklist regression"),
        (2, 3, 2, "Restore action items"),
    ]:
        job = client.submit_experiment(
            versions[previous],
            versions[proposed],
            suite_id=suite["id"],
            suite_version=suite["version"],
            repeats=repeats,
            name=name,
            request_key=f"experiment-{proposed}",
        )
        outcome = client.wait_experiment(job.id)
        if proposed == 2:
            if outcome.verdict != "hold" or outcome.regressions != 1:
                raise RuntimeError("Expected the broken checklist to block the candidate.")
        elif outcome.verdict != "pass" or outcome.improvements != 1:
            raise RuntimeError("Expected the repair to pass both trials.")
        links[name] = "experiments/" + outcome.id
    links["Packages"] = "packages/" + versions[3]

    # A workflow can finish successfully and still miss a required topic.
    client.set_policy(_ENDPOINT, base_version=0, required_text="pilot")
    meetings = [
        "Arun will publish the handbook. The handbook needs a new cover. Review the handbook with Arun. Start the pilot.",
        "Review the pilot budget. Luca will confirm the renewal date.",
        "Send the pilot invite to partners. Maya will prepare the agenda.",
        "Check pilot usage after the weekend. Review the rollout plan.",
        "Nia will collect feedback from the support team.",
        "Book a pilot readiness review with regional leads.",
        "Update pilot documentation and confirm staffing.",
        "Maya will present the pilot results next Wednesday.",
        "Discuss the enterprise launch. Arun will share the adoption report.",
        "Luca will brief the team on support. The team will share support documentation. Review support pricing. Schedule the pilot.",
    ]
    requests = [
        client.submit(_ENDPOINT, text, request_key=f"meeting-{i}", expected_revision=revision)
        for i, text in enumerate(meetings)
    ]
    if any(client.wait_run(job.id).status != "completed" for job in requests):
        raise RuntimeError("Example monitoring requests did not complete.")

    # Hold the eight in-scope requests constant. Two unrelated meetings stay in
    # Monitoring to illustrate incident triage without skewing the comparison.
    sample = [run.id for run, text in zip(requests, meetings, strict=True) if "pilot" in text]
    for version, name in [(4, "Shorter digest"), (5, "Actions first")]:
        replay = client.submit_rehearsal(
            _ENDPOINT,
            versions[version],
            sample,
            name=name,
            expected_revision=revision,
            policy_version=1,
            request_key=f"rehearsal-{version}",
        )
        result = client.wait_rehearsal(replay.id)
        if (
            result.baseline.passed != 8
            or result.regressions != (2 if version == 4 else 0)
            or result.passes_check != (version == 5)
        ):
            raise RuntimeError(f"Unexpected rehearsal result for v{version}.")
        links[name] = "rehearsals/" + result.id

    daily = client.create_schedule(
        _ENDPOINT,
        "Maya will review the pilot metrics. Luca will post a recap.",
        name="Daily pilot briefing",
        expected_revision=revision,
        request_key="briefing",
        interval_seconds=86400,
        max_runs=7,
    )
    deadline = time.monotonic() + 15
    while not daily.occurrences:
        if time.monotonic() > deadline:
            raise RuntimeError("The scheduled briefing did not start.")
        time.sleep(0.05)
        daily = client.schedule(daily.id)
    first = daily.occurrences[0].run_id
    if not first or client.wait_run(first).status != "completed":
        raise RuntimeError("The scheduled briefing did not complete.")
    for key, title, delay, interval, count in [
        ("launch", "Launch readiness review", 7200, 0, 1),
        ("handoff", "Regional handoff", 21600, 43200, 8),
        ("planning", "Weekly planning", 172800, 604800, 4),
    ]:
        plan = client.create_schedule(
            _ENDPOINT,
            f"{title} for the pilot. Check open tasks with the team.",
            name=title,
            expected_revision=revision,
            request_key=key,
            start_at=time.time() + delay,
            interval_seconds=interval,
            max_runs=count,
        )
        if key == "planning":
            client.change_schedule(
                plan.id, "pause", base_version=plan.version, request_key="pause-planning"
            )
    incident = client.endpoint_health(_ENDPOINT).incident
    if not incident or incident.count != 2:
        raise RuntimeError("Expected two completed digests missing the required topic.")
    summary = client.status()
    if summary.unresolved != 1 or summary.blocked or len(summary.schedules) != 4:
        raise RuntimeError("The status report did not match the example workspace.")
    client.set_launch_rules(
        _ENDPOINT,
        base_version=0,
        request_key="demo-launch-rules",
        require_rehearsal=True,
        min_samples=8,
    )
    for version, verdict in [(4, "blocked"), (5, "ready")]:
        report_id = links[f"v{version} test report"].rsplit("/", 1)[1]
        checks = client.preflight(_ENDPOINT, report_id)
        if checks.verdict != verdict:
            raise RuntimeError(f"Expected v{version} launch to be {verdict}.")
        links[f"{verdict.title()} launch"] = f"launches/{_ENDPOINT}/{report_id}"
    links["Activity"] = "activity/endpoint/" + _ENDPOINT
    links["Monitoring"] = "monitoring/" + _ENDPOINT
    links["Schedules"] = "schedules"
    return links


def main(args: argparse.Namespace) -> int:
    """Never open an existing database or connect to a user-supplied server."""
    try:
        import uvicorn

        from .studio import create_studio_app
        from .workspace import StudioSettings
    except ImportError as exc:
        raise ImportError("Install Runefleet with the server extra to use the demo.") from exc

    if not 0 <= args.port <= 65535:
        raise ValueError("Choose a port between 0 and 65535.")
    with TemporaryDirectory(prefix="runefleet-") as folder, socket.socket() as sock:
        sock.bind(("127.0.0.1", args.port))
        port = sock.getsockname()[1]
        settings = StudioSettings(database=Path(folder) / "demo.sqlite3")
        app = create_studio_app(settings=settings)
        app.state.temporary_demo = True
        config = uvicorn.Config(app, loop="asyncio", ws="none", log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 30
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= until:
                    raise RuntimeError("Could not start the demo server.")
                time.sleep(0.02)
            links = _seed(port)
            app.state.demo_regression = links["Regression"]
            if args.check:
                print("Demo passed. Five batches, one regression and two successful promotions.")
                print("Two experiments held the regression and verified the repair.")
                print("Rehearsals caught two omissions in v4. Version 5 passed all eight requests.")
                print("Launch rules blocked v4 and cleared v5. Version 3 remains live.")
                print("Scheduled briefing completed. Monitoring caught two missing topics.")
                return 0
            base = f"http://127.0.0.1:{port}/studio/"
            print(f"Runefleet demo   {base}")
            for title, path in links.items():
                print(f"{title:16} {base}#{path}")
            print("Press Ctrl+C to stop and discard this temporary workspace.", flush=True)
            while thread.is_alive():
                thread.join(timeout=0.5)
        except KeyboardInterrupt:
            return 0
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    return 0

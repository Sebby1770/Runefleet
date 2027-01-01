# Call Studio from Python

`FleetClient` ships with the core Runefleet SDK. Its synchronous HTTP
transport uses Python's standard library. Only the machine serving Studio
needs the server extra.

## Send one request

For a temporary workspace with a ready-to-use endpoint, run
`runefleet demo --port 8000` on a free local port. To keep your work
instead, run `runefleet studio` and [deploy a tested workflow](deployments.md)
as `weekly-digest`. In another terminal with Runefleet installed, run this code.

```python
from runefleet.client import FleetClient

fleet = FleetClient("http://127.0.0.1:8000", timeout=10)
run = fleet.submit(
    "weekly-digest",
    "Maya will publish the demo. Kai will collect feedback.",
    request_key="demo-weekly-001",
)
print(run.id, run.deployment_revision)
result = fleet.wait_run(run.id, timeout=60)
if result.status == "completed":
    print(result.outputs)
else:
    print(result.status, result.error)
```

The submission includes the endpoint revision and the assigned workflow
ID. If a specific revision is required, pass `expected_revision=1` to
`submit`. A concurrent endpoint change before admission returns HTTP 409.
After admission, the run stays on its assigned workflow version.

`fleet.run(run.id)` fetches one snapshot and `fleet.cancel_run(run.id)`
requests cancellation. `result.outputs` maps every completed node with text
output to its text. Inspect `result.nodes` for individual status, errors,
tokens and cost estimates. A missing cost means the provider did not
report a usable estimate.

## Process several inputs

Use the published Builder workflow ID to select the exact version for a
[batch](batches.md). The following example uses the same workflow as the
request above, even if someone has changed the endpoint since then.

```python
batch = fleet.submit_batch(
    run.workflow_id,
    ["Review the design.", "Assign the rollout owner."],
    name="Design review",
    request_key="demo-design-001",
)
results = fleet.wait_batch(batch.id, timeout=90)
for row in results.rows:
    print(row.status, row.outputs)
```

Rows stay in input order. Each row contains outputs from the workflow's
final nodes. Fetch `fleet.run(row.run_id)` for intermediate steps when
`row.run_id` is available. Expired rows retain their position and status.

`fleet.batches()` returns the workspace's row limit and recent summaries.
Use `fleet.batch(batch.id)` to check progress or
`fleet.cancel_batch(batch.id)` to stop outstanding work.

## Compare versions and save a portable copy

With the demo running on port 8000, export the candidate and the exact suite
revision used in the comparison. The demo uses built-in operations, so you
can repeat its checks locally.

```python
from pathlib import Path
from runefleet.client import FleetClient

fleet = FleetClient("http://127.0.0.1:8000")
sample = next(
    item for item in fleet.experiments().experiments
    if item.name == "Restore action items"
)
result = fleet.experiment(sample.id)
print(result.verdict, result.candidate.pass_pct)
bundle = fleet.export_package(
    result.candidate_id, suite_id=result.suite_id, suite_version=result.suite_version
)
Path("digest.runefleet.json").write_text(bundle.package.to_json(), encoding="utf-8")
print(bundle.package.run_tests()["passed"])
```

See [running a paired experiment](experiments.md#use-python-and-ci) for
submission, retries and limits. Use `fleet.cancel_experiment(id)` to stop
remaining runs or `fleet.experiment_report(id)` to save passing evidence.
Neither operation promotes a workflow. For [package transfer](packages.md#use-the-python-sdk),
preview the dependencies on the destination before importing a copy.

## Inspect rehearsals and preview monitoring changes

In the demo, read the most recent rehearsal and compare draft policy
results with the existing checks. These operations start no runs.

```python
from runefleet.client import FleetClient

fleet = FleetClient("http://127.0.0.1:8000")
latest = fleet.rehearsals(endpoint="weekly-digest", limit=1)
if latest.rehearsals:
    job = fleet.rehearsal(latest.rehearsals[0].id)
    print(job.regressions, job.changed_outputs, job.passes_check)

policy = fleet.endpoint_health("weekly-digest").policy
preview = fleet.preview_policy(
    "weekly-digest", base_version=policy.version, forbidden_text="review"
)
print(preview.new_breaches, preview.cleared)
```

A preview replaces the whole policy in memory. Omitted fields take their
defaults. Only `set_policy` persists changes. See the [submission example](rehearsals.md#use-the-python-client)
before replaying recorded inputs against a new version.

## Inspect launch requirements and recent changes

The demo has two candidates that pass the original suite. Inspect the
server verdict for each, then list the most recent endpoint changes.

```python
name = "weekly-digest"
target = fleet.launch(name)
for report in target.candidates:
    plan = fleet.preflight(name, report.report_id)
    print(report.workflow_version, plan.verdict, len(plan.schedules))
    for check in plan.checks:
        if check.status in {"hold", "pending"}:
            print(check.message)

page = fleet.activity(endpoint=name, hours=24, limit=10)
for event in page.events:
    print(event.actor, event.action, event.subject)
```

Use `fleet.launches()` to see other endpoints and the review queue. See
[Launch control](launch-control.md#promote-from-python) for a promotion
pinned to the reviewed snapshot and [Activity](activity.md#cli-and-python)
for filters and pagination.

## Review and change an endpoint

`fleet.deployments()` returns the current endpoints and eligible reports.
`fleet.deployment("weekly-digest")` returns the current revision, its
history and recent runs. To create another endpoint, use an eligible
report ID you have reviewed.

```python
import os

revision = fleet.change(
    "weekly-preview",
    "promote",
    report_id=os.environ["APPROVED_REPORT_ID"],
    base_revision=0,
    request_key="preview-deploy-001",
)
print(revision.name, revision.revision, revision.workflow_version)
```

For changes to existing endpoints, supply the last revision you reviewed
as `base_revision`. Pass a new key for each change. Use `"pause"` or
`"resume"` without a report ID. To roll back, pass `"rollback"` and
`target_revision` set to an earlier promotion. On HTTP 409, reload and
review the current state before changing it.

## Connect to a protected workspace

Give the client the server's origin and any mount prefix. The client adds
`/studio/api`. This example reads the URL and bearer token from your
application's environment.

```python
import os
from runefleet.client import FleetClient

fleet = FleetClient(
    os.environ["RUNEFLEET_URL"],
    token=os.environ["RUNEFLEET_TOKEN"],
    timeout=10,
)
```

Use HTTPS for remote connections. HTTP is limited to loopback addresses,
with `localhost` mapped to `127.0.0.1`. The client connects directly,
ignores proxy environment variables and rejects redirects. It accepts
responses up to 16 MiB. Keep tokens and sensitive workflow outputs out of
logs.

## Operate a deployment

```python
snapshot = fleet.status()
print(snapshot.unresolved, snapshot.blocked, snapshot.partial)
for endpoint in snapshot.endpoints:
    print(endpoint.name, endpoint.passed, endpoint.breached, endpoint.p95_ms)
```

Use `fleet.status()` for the [compact report](operations.md#check-workspace-status).
Use `fleet.health()` and `fleet.endpoint_health("weekly-digest")` for versioned
checks, recent requests and [incident review](monitoring.md). Use
`fleet.schedules()` to list plans. The [schedule guide](schedules.md)
covers preview, creation and changes with revision checks.

## Handle retries

- Store a distinct request key for each logical submission or change. Use
  1–160 characters without whitespace. If a response is lost, repeat
  **the same operation and inputs with the same key**. The server can
  return the recorded operation. Repeating the example keys in this guide
  intentionally retrieves earlier work. The client never resubmits automatically.
- The constructor timeout bounds blocking socket operations. The wait
  methods set a polling deadline in seconds and return terminal states,
  including failures and cancellations. A `TimeoutError` ends the wait.
  Use the saved ID to reconnect. Execution can continue on the server.
- Catch `runefleet.client.FleetError` for HTTP and transport errors.
  Its `status` is the HTTP code when available and `None` for connection
  or response-format errors. Validation failures in local method arguments
  raise `ValueError`.
- Agent tools that perform side effects still need their own retry
  protections. See [worker recovery](durable-runs.md#recovery-and-side-effects).

# Schedule a deployed workflow

[Desktop preview](images/schedules.png) · [Mobile preview](images/schedules-mobile.png) · [Workspace status](operations.md#check-workspace-status)

Use **Schedules** to run a [tested deployment](deployments.md) once or at a
fixed interval. Studio sends the same prompt with each request. Each run
has its own ID, limits, results and [monitoring history](monitoring.md).

## Try it with the offline demo

1. Run `runefleet demo --port 8000` on a free local port and open
   [Schedules](http://127.0.0.1:8000/studio/#schedules). The demo uses a
   temporary database and an offline workflow.
2. Choose **New schedule**, select `weekly-digest` and enter a name and
   prompt, such as “Maya will review the release notes by Friday.”
3. Choose **Now**, **Hourly**, and **2** total runs. Select **Review schedule**
   to check the endpoint revision, workflow version and local times.
   Choose **Create schedule** to start.
4. Open **Inspect run** when the first request appears in **Run history**.
   Use **Pause schedule** to hold the second request. Choose **Stop schedule**
   to end it permanently.

For persistent schedules, run `runefleet studio --database ./studio.sqlite3`
and [create your own endpoint](deployments.md). Studio's server must be
running to admit work. You can close the browser. Restart Studio with the
same database, identities and agent profiles to continue.

## Timing and limits

- Choose **Once** or an interval of 60 seconds to 30 days. Recurring
  schedules send 2–100 requests, including the first. A workspace can
  have 100 open schedules, including paused and blocked ones.
- Daily and weekly intervals are fixed elapsed durations. Calendar times
  use the browser's time zone and can shift with daylight saving time.
  The preview shows up to five planned requests. Queueing and server
  availability affect the actual start time.
- Each schedule waits while its previous run is queued or running.
  When several times have passed, Studio dispatches only the latest due
  slot and records the earlier ones as skipped. This also applies after
  a restart, a pause or a delay because the workspace queue was full.
- For example, an hourly schedule is due at 09:00. Studio restarts at
  11:15. It sends one request for 11:00, records two skipped slots and
  keeps 12:00 as the next time. Skipped slots leave the remaining request
  count unchanged. A missed one-time request also runs when Studio returns.
- **Completed** means all requests have been sent. Each dispatched run
  counts once, including a failure or cancellation. Open its history for
  the result. Pausing or stopping affects future dispatches only.
- Studio records the run, its endpoint revision and its schedule occurrence
  in one SQLite transaction. Multiple server workers can share the same
  local database. See [run recovery](durable-runs.md#recovery-and-side-effects)
  for actions a provider or tool might repeat after an interruption.

## Resolve a blocked schedule

A schedule pins the endpoint revision you reviewed. Promotion, rollback,
pause and resume each create a new revision, even when the underlying
workflow version stays the same. Resume a paused endpoint first. Select
**Review revision**, check the new workflow and prompt, then choose
**Confirm rebind**. This authorizes the current revision under your
identity. A paused schedule stays paused.

**A due request can start immediately after creation, resume or rebind.**
Agent workflows can call tools and incur provider charges on every run.
Pause the schedule before rebinding if you need time to review it. Each
request uses Studio's usual [run limits](durable-runs.md#limits-and-data-handling).
The run count bounds submissions. The cost and token limits apply per run.

Workspace admission pauses, full queues and unavailable pinned agent
profiles defer dispatch. Studio retries automatically when the block
clears. A changed engine may require a new test report, promotion and
rebind. If the prompt now contains a configured restricted value, stop
the schedule and create a replacement.

## Permissions and stored data

Every member of the workspace can read schedules, including prompts.
Operators and admins can create and manage them. Studio checks that the
owner still has operator access before each dispatch. If the owner loses
access, another operator can review and rebind the schedule.

Local Studio and workspaces with a bearer identity map or file support
unattended runs. The scheduler stores the owner's workspace and user
name. It never stores a bearer token. A request-only
`identity_resolver` cannot authenticate a timer. These workspaces can
inspect schedules and stop or pause them.

Choose non-sensitive names and prompts. Schedule definitions, including
their prompts, persist in the workspace database after completion or
stop. Audit records and occurrence timestamps also persist. Run data
follows [run retention](durable-runs.md#limits-and-data-handling).
Deleted and expired runs show `expired` with a null `run_id` in history.

## Python example

The following [FleetClient](client.md) example previews and creates two
offline demo requests. Keep the plan and key if retrying a lost response.

```python
from runefleet.client import FleetClient

fleet = FleetClient("http://127.0.0.1:8000")
target = fleet.deployment("weekly-digest").deployment
plan = dict(
    endpoint=target.name,
    expected_revision=target.revision,
    name="Release notes review",
    prompt="Maya will review the release notes by Friday.",
    interval_seconds=3600,
    max_runs=2,
)
preview = fleet.preview_schedule(**plan)
print(preview.workflow_name, preview.workflow_version, preview.preview)
if preview.requires_agents:
    raise SystemExit("Review provider and tool access before scheduling this workflow.")

created = fleet.create_schedule(**plan, request_key="review-schedule-001")
print(created.id, created.next_at)
```

Call `fleet.schedules()` for the workspace list. Read a fresh snapshot
before applying a change.

```python
current = fleet.schedule(created.id)
for request in current.occurrences:
    print(request.number, request.run_id, request.status)

if current.status == "scheduled":
    paused = fleet.change_schedule(
        current.id,
        "pause",
        base_version=current.version,
        request_key="review-pause-001",
    )
    print(paused.status)
```

## HTTP API

All paths are relative to `/studio/api`. Times are Unix seconds.
Use an authenticated request over HTTPS for a protected workspace.

| Request | Result |
| --- | --- |
| `GET /schedules` | Server time, unattended access flag and summaries of open schedules plus up to 30 closed schedules. |
| `POST /schedules/preview` | Validates the plan, checks the deployment and returns planned times without saving or running it. |
| `POST /schedules` | Creates a schedule and returns its full detail with HTTP 201. |
| `GET /schedules/{id}` | Returns detail, the next planned times and all occurrences, newest first. |
| `POST /schedules/{id}` | Applies a change and returns updated detail. |

A plan requires `name` (1–80 characters on one line), `prompt` (1–4,000
characters), `endpoint` and `expected_revision`. Both name and prompt must
contain visible text. Use `start_at` up to 365 days ahead or omit it for
immediate dispatch. The server accepts up to 60 seconds of clock skew
in the past. For a single request, omit `interval_seconds` and `max_runs`
or set them to 0 and 1. For repeats, supply both as integers.

Creation and changes also require a workspace-unique `request_key` of
1–160 characters without whitespace. Retrying the same accepted request
as the same user returns current detail. Reusing its key for another
request returns HTTP 409.

Changes require the current schedule `version` as `base_version` and an
`action` of `pause`, `resume`, `rebind` or `stop`. Include `expected_revision`
only for `rebind`. A conflicting version or stale endpoint revision
returns HTTP 409. Refresh and review before submitting a new change.

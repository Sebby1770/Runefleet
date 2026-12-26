# Monitor deployed workflows

[Desktop preview](images/monitoring.png) · [Mobile preview](images/monitoring-mobile.png) · [Workspace status](operations.md#check-workspace-status)

A run can finish successfully and still miss a deadline or leave out an important topic. **Monitoring** checks the results of [deployment requests](deployments.md), including scheduled runs. It reads recorded evidence in your workspace. Viewing results and editing checks never call a model, send a notification or pause an endpoint.

## Investigate a missing topic

Start a temporary workspace with the [server extra](../README.md) installed.

```sh
runefleet demo --port 8000
```

1. Open [Monitoring → weekly-digest](http://127.0.0.1:8000/studio/#monitoring/weekly-digest). Two completed digests are missing the required word “pilot”. Both belong to one open incident.
2. Select a breach under **Requests** or in the latency chart. **Inspect run** opens the recorded execution. **Compare with passing run** helps you locate where the results diverged. Check **Revisions** to see which endpoint revisions served those requests.
3. Choose **Acknowledge** to record who's investigating. A note is optional. New breaches join the same incident while it remains open.
4. Review the source notes and decide how to handle the omission. For this demo, choose **Resolve incident** and record “Both source notes covered other topics. Accept these two exceptions.” Select **Confirm resolution**. The incident closes and the original pass rate stays visible.
5. Open **Activity** to see the decisions and policy history. Try **Edit checks**, replace the required text with `Thursday` and select **Save checks**. The new version immediately evaluates the same requests, including the two you just reviewed. Earlier decisions stay in Activity.

Use a fresh request key when submitting another request to the endpoint. A new breach after resolution starts a new incident. A later passing request alone leaves the existing incident open.

## Preview a policy change

A proposed rule can clear the incident you are investigating while creating
new breaches elsewhere. Check both effects on the same recorded requests.

1. Start a fresh demo and open [Monitoring → weekly-digest](http://127.0.0.1:8000/studio/#monitoring/weekly-digest).
   Choose **Edit checks**. Viewers can use **Try checks**.
2. Clear `pilot` from **Required text**. Enter `review` in **Forbidden text**
   and select **Preview impact**. Pressing Enter in a field also previews the draft.
3. The draft clears both existing breaches and flags eight requests that
   passed before. Five of 13 would pass. Choose **New breaches** or **Cleared**,
   expand a request, then select **Inspect run** to check the recorded output.
   Return to the draft by closing the run details.
4. Use **Reset draft** to restore the values from when you opened the editor.
   Close without saving to keep the original policy and incident.

![Preview of proposed checks with eight new breaches and two cleared requests](images/policy-preview.png)

The bands show how many requests move between passing and breaching.
**Reasons changed** counts requests that breach both policies but fail
different checks. The inspector lists both sets of reasons. Active and
cancelled requests appear under **All** and stay outside both pass rates.

Preview uses a single snapshot of retained results. It does not start agents,
store the draft or change incident decisions. Editing any field clears the
previous comparison. Only an operator or admin can **Save checks**, which
starts a fresh triage history and evaluates the requests available at that
time. If a teammate saves a different version, refresh before editing again.

To test a different version of the workflow itself, an operator can choose
**Rehearse version** and select requests for a [rehearsal](rehearsals.md).
That operation executes the candidate and can call providers or tools.

## How checks work

The policy belongs to an endpoint and survives promotion, rollback and pause. Version 0 checks for execution failures and blank final outputs. Each save replaces all optional rules, increments the policy version and starts a fresh triage history for that version. Every execution failure counts as a breach.

| Setting | Behavior on completed runs |
| --- | --- |
| Require every final output | Enabled by default. Each node with no downstream consumers must produce a nonblank string. |
| Required text | At least one individual final output must contain this literal substring. |
| Forbidden text | Any final output containing this literal substring causes a breach. |
| Latency limit (ms) | The time from admission to completion, including queue time, must be at most this many milliseconds. Accepts integers from 1 to 86,400,000. |
| Cost limit (USD) | The sum of reported costs across all nodes must stay at or below this amount. An unreported node cost also causes a breach. Accepts positive amounts up to 1,000,000. |

Text checks ignore case, trim surrounding whitespace from the rule and accept up to 160 characters each. Leave either field blank to disable it. Required text cannot contain the forbidden text. Matching uses each retained final output independently and ignores intermediate steps. A completed run whose saved snapshot exceeds 512 KiB is flagged because its result cannot be verified within the monitoring limit.

The cost check uses reported node estimates. It does not enforce a budget or account for provider charges missing from the saved results. Use [workspace limits](durable-runs.md#limits-and-data-handling) to control execution.

## Read the numbers

- Each endpoint includes up to 100 retained requests, newest admissions first, across all revisions. **Revisions** groups that same sample by the revision used at admission. Builder tests and undeployed runs stay outside this sample.
- **Pass rate** divides passing requests by all passes and breaches. Active and cancelled requests are counted separately. **P95** uses the nearest rank among completed requests, including completed runs with policy breaches. An empty denominator yields `null`.
- **Degraded** means at least one unresolved breach. **Healthy** means at least one assessed request and no unresolved breaches. **No results** (`idle`) means no passes or breaches. Pause state is independent.
- Resolving an incident covers only the breaches reviewed under its current policy. A breach also leaves the current view when the request expires, is deleted or rolls out of the sample. The latest 50 policy versions and 50 retained triage events are visible in Activity. Each event follows the retention of the latest affected run. Policies and audit entries persist.
- Workspace members can read checks and notes. Only operators and admins can change checks or triage incidents. Keep sensitive values out of both fields. Studio rejects values caught by its redaction rules.

## Use the API

Paths below are relative to `/studio/api`. All monitoring timestamps use Unix seconds. Use the server's normal credentials for a protected workspace.

| Method and path | Result |
| --- | --- |
| `GET /status` | Compact endpoint and schedule summaries from one workspace snapshot. Excludes stopped and completed schedules. |
| `GET /status-report` | JSON with an `html` field containing a rendered copy of the same type of status summary. Check endpoint and schedule names before sharing. |
| `GET /health` | Up to 50 endpoint summaries in name order, including the latest request, up to 20 `recent_verdicts` newest first and any current incident. Top-level `partial` indicates more endpoints exist. |
| `GET /health/{name}` | Summary with `runs`, `revisions`, `policies` and `history`. An endpoint's `partial` indicates older retained requests exist. |
| `POST /health/{name}/preview` | Any workspace member can submit a complete draft with `base_version`. Returns current and draft statistics, transition counts and up to 100 request summaries with both verdicts and reason lists. A stale base returns HTTP 409. |
| `POST /health/{name}/policy` | Supply `base_version` and the complete replacement policy. Omitted checks revert to defaults. Returns the new policy with HTTP 201. |
| `POST /health/{name}/triage` | Supply the incident's current `token`, an `action` of `acknowledge` or `resolve`, and a `note` of up to 500 characters. Resolution requires a nonblank note. Returns the recorded action with HTTP 201. |

The [Python client](client.md) exposes the same operations. This example assumes the local demo and prints the affected requests before making any changes.

```python
from runefleet.client import FleetClient

fleet = FleetClient("http://127.0.0.1:8000")
for endpoint in fleet.health().endpoints:
    print(endpoint.name, endpoint.health, endpoint.pass_pct)

report = fleet.endpoint_health("weekly-digest")
for run in report.runs:
    if run.verdict == "breach" and run.triage != "resolved":
        print(run.id, run.revision, run.reasons)
```

Preview the impact of replacing the existing text rule. Both preview and
save reset omitted fields to defaults. The preview response excludes prompts,
output text and the draft rules.

```python
preview = fleet.preview_policy(
    report.name,
    base_version=report.policy.version,
    forbidden_text="review",
)
print(preview.current.pass_pct, preview.draft.pass_pct)
print(preview.new_breaches, preview.cleared, preview.changed_reasons)
for request in preview.runs:
    if request.change != "unchanged":
        print(request.id, request.change, request.reasons, request.draft_reasons)
```

After reviewing the evidence, acknowledge the same snapshot.

```python
if report.incident and report.incident.status == "open":
    fleet.triage(
        report.name,
        "acknowledge",
        token=report.incident.token,
        note="Checking the meeting source notes.",
    )
```

To replace the policy, fetch the current version and explicitly provide the settings you want to keep.

```python
current = fleet.endpoint_health("weekly-digest").policy
fleet.set_policy(
    "weekly-digest",
    base_version=current.version,
    require_output=current.require_output,
    required_text=current.required_text,
    forbidden_text=current.forbidden_text,
    max_cost_usd=current.max_cost_usd,
    max_latency_ms=5000,
)
```

A stale policy version, an unchanged policy or a stale incident token returns HTTP 409. New breaches, a changed policy, a concurrent decision or a breach leaving the sample can invalidate a token. Fetch the endpoint again and review the changes before acting.

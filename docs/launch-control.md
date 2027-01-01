# Launch control

Use [Launch control](http://127.0.0.1:8000/studio/#launches) to decide whether a
tested workflow is ready to replace the version serving a [deployment](deployments.md).
A preflight reads the saved evidence and lists affected schedules. It never runs a
workflow, calls a provider, requests approval or changes traffic.

![Launch checks for a tested workflow and the schedules affected by promotion](images/launch-control.png)

[Mobile preview](images/launch-control-mobile.png) · [Track changes in Activity](activity.md)

## Compare two passing candidates

Start `runefleet demo --port 8000` and open
[weekly-digest](http://127.0.0.1:8000/studio/#launches/weekly-digest). The demo
requires a passing [rehearsal](rehearsals.md) with eight requests.

1. Choose **v4** under **Candidate report**. The saved suite passed. Two recorded
   requests lost the required word “pilot” in rehearsal, so promotion is blocked.
   Open the rehearsal to inspect the differences.
2. Select **v5**. The candidate passed all eight requests. Review the schedules
   that would stop dispatching on the current revision and download a brief.
   This leaves v3 serving traffic.
3. To try the change in the demo, select **Promote v5** and confirm. Review
   each [schedule](schedules.md) before accepting the new endpoint revision.
   Use [Deployments](http://127.0.0.1:8000/studio/#deployments/weekly-digest)
   to roll back to a previous promotion.

## Set safeguards for an existing endpoint

An administrator can choose **Edit rules** and save a complete replacement.
Each save creates a new rule version. The initial version is 0 and all extra
checks are optional. Creating an endpoint still requires passing tests.

| Check | Requirement |
| --- | --- |
| Test suite | Always required. The latest report for the workflow must satisfy [deployment eligibility](deployments.md#eligibility-and-access) on the endpoint's original suite. |
| Rehearsal | When required, the latest attempt on this endpoint and candidate must pass with at least the configured number of distinct requests (1–10). It must match the current endpoint revision, monitoring policy and candidate engine. A newer pending, held, cancelled or expired attempt supersedes an earlier pass. |
| Evidence age | An optional limit of 1–8,760 hours starts at the oldest underlying test execution or required candidate replay. Regrading old tests leaves their execution dates unchanged. Recorded baseline traffic follows workspace retention. |
| Independent approval | An operator or administrator requests a review. A different approver or administrator accepts or rejects it. The requester or an administrator can withdraw a pending request. |

Choose a sample minimum within the [workspace rehearsal limit](rehearsals.md#start-a-rehearsal).
Rehearsals compare different saved versions of the same workflow. To replace
only a test report for the version currently serving, a required rehearsal
cannot be satisfied. A single-user server also cannot provide independent
approval. Configure distinct [workspace identities](release-studio.md#connect-a-team) before
turning on that rule.

## Review, then promote

A **blocked** result identifies checks to resolve. A **review** result means
the other checks passed and independent approval remains outstanding. Open the
candidate, choose **Request review** and explain why the proposed change is
appropriate. A reviewer opens the same candidate from the review queue, inspects
the evidence, then records a decision and note. Each note needs 1–500 characters.

Approval applies to the exact test report, endpoint revision, health policy,
launch rules and latest rehearsal evidence seen by the reviewer. Changing any
of these, losing required evidence or exceeding its age limit requires a fresh
review. A rejected or withdrawn request remains in history. An operator can
submit a new request after revisiting the evidence.

**Ready** means the current checks pass. An operator or administrator still
has to promote. Studio rechecks the evidence in the same database transaction
as the deployment change, including promotions from older clients. A
successful promotion records the new revision on the approval. Pause,
resume and rollback remain available under the existing deployment rules.
Each changes the endpoint revision, so previous reviews cannot authorize a new
promotion. A paused endpoint stays paused across promotions and rollbacks.

## Run a read-only CI check

Replace `REPORT_ID` with the candidate's test report ID. Use `--url` for a
different Studio origin and set `RUNEFLEET_TOKEN` for shared workspaces.

```sh
runefleet launch weekly-digest REPORT_ID --check --json --html brief.html
```

For a successful lookup, `--check` returns 0 for **ready** and 3 for **blocked**
or **review**. The JSON summary goes to standard output. The printable HTML
brief records a snapshot. Both omit review notes, user identities, inputs,
outputs and the preflight token. A viewer can run this check.

## Promote from Python

Use a separate [FleetClient](client.md) for each authenticated identity.
This example checks one candidate and prints any remaining work.

```python
import os
from runefleet.client import FleetClient

client = FleetClient(token=os.getenv("RUNEFLEET_TOKEN"))
endpoint = "weekly-digest"
report_id = os.environ["REPORT_ID"]
plan = client.preflight(endpoint, report_id)
for check in plan.checks:
    print(check.label, check.status, check.message)
```

After reviewing the candidate and schedule impact, use a new request key
for this change. Keep the exact arguments for a retry after a lost response.

```python
from uuid import uuid4

if not plan.can_promote:
    raise SystemExit("Inspect launch checks and operator permissions first.")
change = dict(
    base_revision=plan.deployment.revision,
    report_id=plan.candidate.report_id,
    launch_token=plan.token,
    request_key=uuid4().hex,
)
revision = client.change(endpoint, "promote", **change)
print(revision.name, revision.revision)
```

The optional `launch_token` also protects against a changed preflight, including
changes to the displayed schedule list. If Studio returns HTTP 409, refresh the
preflight before deciding on another change.

## API reference

All paths are relative to `/studio/api`. The server derives the workspace and
identity from authentication. All workspace roles may read the following records.

| Method and path | Purpose | Python method |
| --- | --- | --- |
| `GET /launches` | Endpoints, eligible alternatives and the latest 50 reviews | `launches()` |
| `GET /launches/{endpoint}` | Endpoint, candidates, rules and up to 50 reviews, rule versions and deployment revisions each | `launch(endpoint)` |
| `GET /launches/{endpoint}/preflight/{report_id}` | Evidence, checks, affected schedules, expiry and permitted actions | `preflight(endpoint, report_id)` |
| `GET /launches/{endpoint}/preflight/{report_id}/brief` | Printable snapshot in the JSON field `html` | `runefleet.launch.render_brief(plan)` |
| `POST /launches/{endpoint}/rules` | Admin replaces rules using `base_version`, `require_rehearsal`, `min_samples`, `max_age_hours` and `require_approval`. Omitted options reset to defaults. | `set_launch_rules(...)` |
| `POST /launches/{endpoint}/reviews` | Operator submits `report_id`, preflight `token` and `note` | `request_launch_review(plan, ...)` |
| `POST /launches/{endpoint}/reviews/{review_id}` | Record `action` of `approve`, `reject` or `withdraw` with a `note` | `decide_launch(...)` |
| `POST /deployments/{endpoint}` | Promote using `action`, `base_revision`, `report_id` and optionally `launch_token` | `change(...)` |

POST requests require a `request_key` of 1–160 characters without whitespace.
The three launch commands share a key space per workspace. Retrying the same
accepted command as the same user returns the recorded rule version or the
same review with its current status. New inputs need a fresh key. Missing,
expired or inaccessible reports return HTTP 404. A retained report that has
been superseded can still explain a blocked preflight. List responses set
`partial` when older records are omitted. Times are Unix seconds.

Rule versions, review notes, identities and audit metadata persist with the
endpoint. Keep notes free of secrets and customer data. The server rejects
configured sensitive values in new notes and applies current redaction on
read. Run inputs, outputs and evidence follow
[workspace retention](durable-runs.md#limits-and-data-handling).

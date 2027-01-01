# Deploy a tested workflow

[Desktop preview](images/deployments.png) · [Mobile preview](images/deployments-mobile.png) · [Python client](client.md)

Give callers one URL, such as `/studio/api/deployments/weekly-digest/runs`. You can change the workflow behind that address without editing every caller. The endpoint lives on your existing Studio server and uses its credentials, workspace and execution limits. Creating it does not start a public hosting service.

## Ship a version and try a rollback

Start Studio in a checkout with the server extra installed.

```sh
python -m runefleet.studio --database ./studio.sqlite3
```

1. Open [Builder](http://127.0.0.1:8000/studio/#builder). Choose **Meeting digest** from the workflow library and select **Test workflow → Save & open tests**.
2. In [Test lab](workflow-tests.md), select **Run 3 cases → Save & run tests**. After all three pass, choose **Deploy workflow**.
3. Enter `weekly-digest` under **Endpoint name**. Select **Create endpoint** and use **Send request** to try a short task. Inspect its entry in **Run history**.
4. Open the test report and choose **Edit workflow**. Select **Digest** in Builder. Change **Output note** to “Reviewed by the product team.” Save and run the same tests on the new version. Saving a workflow leaves the serving version unchanged.
5. On the passing report, choose **Deploy workflow**, select `weekly-digest` as the **Deployment target** and choose **Promote version**. New requests now use v2.
6. Open [Deployments](http://127.0.0.1:8000/studio/#deployments) and select the endpoint. Choose **Roll back to v1 → Confirm rollback**. Send another request with a new key to see v1 in use again.

The workflow version identifies the immutable Builder definition. A separate **endpoint revision** increases on every change, including pause, resume and rollback. In this example, endpoint revision 3 serves workflow v1.

Choose **View health** for [checks and incident history](monitoring.md).
**Schedule run** creates a [schedule](schedules.md) pinned to the current
endpoint revision. Each revision change blocks future scheduled requests
until an operator explicitly reviews and accepts the new revision.

## Call from another program

Use [FleetClient](client.md) from Python or send an HTTP request as shown below. Choose a distinct request key for each task. Keep it until the response arrives so a lost connection can be retried safely. These examples assume the default local server. For a protected workspace, include its bearer token on every call over HTTPS and keep the token out of prompts, URLs and logs.

```sh
api=http://127.0.0.1:8000/studio/api
curl --fail-with-body -X POST "$api/deployments/weekly-digest/runs" \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Maya will share a demo by Friday.","request_key":"weekly-demo-001"}'
```

HTTP 202 returns a [durable run](durable-runs.md) snapshot with its `id`, `workflow_id`, `deployment` and `deployment_revision`. To inspect progress, replace the placeholder with the returned ID.

```sh
id=REPLACE_WITH_RUN_ID
curl --fail-with-body -N "$api/runs/$id/events?after=0"
curl --fail-with-body "$api/runs/$id"
```

A caller that needs a specific reviewed version can add `"expected_revision": 3` to the submission. If the endpoint changed before admission, Studio returns HTTP 409. Omitting that field selects the current live revision at admission. Already queued and running requests keep the workflow they were assigned.

Request keys are scoped to the workspace and endpoint. A retry with the same key, user and prompt returns the original run even after a promotion or pause. A different user or prompt with that key gets HTTP 409. A deleted or expired run returns HTTP 410 and its key stays reserved. Reusing the key avoids duplicate **submissions**. For side effects inside an agent, follow the [worker recovery guidance](durable-runs.md#recovery-and-side-effects).

## Review recorded traffic before promoting

When replacing a version, the promotion form displays the most recent
[rehearsal](rehearsals.md) for that endpoint and candidate. Choose **View
rehearsal** to inspect changed outputs or **Rehearse first** to pick recorded
requests. Starting a rehearsal runs the candidate and may call providers.
It leaves routing and schedules unchanged.

![The saved tests passed, but a rehearsal caught two regressions](images/promotion.png)

Select **Review launch** to see the checks and schedules affected by the
change. Rehearsals are advisory by default. An administrator can require a
passing rehearsal, limit the age of evidence or require an independent
review in [Launch control](launch-control.md). These rules apply to every
promotion on that endpoint, including requests from older clients.
Creating an endpoint, pause, resume and rollback keep their existing behavior.

Use the [launch check](launch-control.md#run-a-read-only-ci-check) to evaluate
the complete set of requirements or [check a rehearsal](rehearsals.md#check-a-result-in-ci)
to require that particular result in CI. After a change, choose **Endpoint
activity** to [follow events](activity.md) across workflows and schedules.

## Eligibility and access

- An operator or admin can change an endpoint and submit requests. All workspace members can read its history and follow the associated runs. Studio derives the workspace from the authenticated identity.
- A promotion needs the latest server-graded report for that workflow version and the current revision of the selected suite. Every case must pass. Evidence must still exist and match the installed workflow engine. Every [agent profile](agent-profiles.md) must still be available at its pinned revision.
- For each case, Studio also checks when the underlying runs finished. A later
  graded failure for the same workflow version, suite revision and case blocks
  promotion, even if you just saved a new report from older passing runs.
  Rerun the failing case and save a passing report. Other passing cases can
  reuse their existing evidence.

- An endpoint keeps its original workflow and suite IDs. New versions of either can qualify through new passing reports. To switch to a different suite, create a different endpoint.
- **Pause endpoint** blocks new requests through that address. Accepted jobs continue. Direct Builder runs and other endpoints have independent admission. Use the workspace pause to block new work across the workspace. A promotion or rollback preserves the endpoint's pause state.
- Rollback can restore an earlier promotion even after its test inputs and outputs expire. The pinned engine and profiles must still be available. Changes to the installed engine require new tests before a new version can serve requests.
- The audit log and revision history persist. Revision records retain names, IDs, authors, timestamps and test counts. Run prompts, outputs and test evidence follow [run retention](durable-runs.md#limits-and-data-handling). Treat prompts and outputs as visible to your workspace. Server agents can make billable calls or use tools.

## Manage endpoints through the API

Paths are relative to `/studio/api`. Endpoint names are 1–48 characters, start with a lowercase ASCII letter and allow lowercase ASCII letters, digits and single internal hyphens.

| Method and path | Purpose |
| --- | --- |
| `GET /deployments` | List current `deployments` and eligible `candidates`. |
| `GET /deployments/{name}` | Read `deployment`, all revisions in `history` and up to 20 recent `runs`, newest first. |
| `POST /deployments/{name}` | Apply a change and return the recorded revision with HTTP 201. |
| `POST /deployments/{name}/runs` | Submit a nonblank `prompt` of up to 4,000 characters and a `request_key`. Optionally include `expected_revision`. |

All POST requests need a `request_key` of 1–160 characters without whitespace. Changes and run submissions have independent key spaces. Change requests also require an `action` and the current `base_revision`. Use 0 when creating an endpoint. A stale revision returns HTTP 409. Fetch the latest state before deciding whether to try again. Retrying an identical accepted change with its original key and user returns that recorded revision.

| Action | Additional field |
| --- | --- |
| `promote` | `report_id` from an eligible candidate. For an existing endpoint, add `launch_token` from the preflight to require the exact reviewed snapshot. |
| `rollback` | `target_revision` of an earlier promotion serving a different report |
| `pause`, `resume` | None |

This example creates a second endpoint from a passing report.

```sh
report_id=REPLACE_WITH_CANDIDATE_REPORT_ID
curl --fail-with-body -X POST "$api/deployments/weekly-preview" \
  -H 'Content-Type: application/json' \
  -d "{\"action\":\"promote\",\"report_id\":\"$report_id\",\"base_revision\":0,\"request_key\":\"deploy-001\"}"
```

`created` and `tested_at` are Unix seconds. A run's `started` field is Unix milliseconds. `report_available` tells you whether the original report is still accessible. It can be true for an older report that is no longer eligible for a fresh promotion.

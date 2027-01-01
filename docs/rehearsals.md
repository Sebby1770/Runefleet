# Rehearse a workflow change with recorded requests

A rehearsal answers a specific release question. Would the candidate have
met the endpoint's checks on the inputs people actually sent? Choose past
[deployment requests](deployments.md), run the candidate once per selected
input, and compare its final outputs with the saved results. The endpoint
keeps serving its current workflow. Rehearsals never resolve incidents,
publish test reports or promote candidates.

![Two of eight recorded requests regress on a shorter digest](images/rehearsals.png)

[Mobile view](images/rehearsals-mobile.png) · [Printable example](images/rehearsal-brief.png) · [Promotion review](images/promotion.png)

## Find a regression the tests missed

Start `runefleet demo --port 8000` with the server extra installed and open
[Rehearsals](http://127.0.0.1:8000/studio/#rehearsals). The demo is offline.
Two versions of **Meeting digest** passed the same three saved test cases.

1. Open **Shorter digest**. Version 4 shortened the output. It passed six
   of eight recorded requests. Select **Regressions** and open the request
   about Arun's handbook. The final digest dropped the sentence about
   starting the pilot. The endpoint requires the word “pilot”.
2. Choose **Compare outputs** to trace the change through the agents.
   **View in monitoring** opens the recorded request at the live endpoint.
3. Return to **All rehearsals** and open **Actions first**. Version 5 puts
   the checklist first. All eight inputs pass. Inspect **Output changes**
   to check whether the new order is useful to readers.
4. Choose **Download brief** for a printable summary. **View candidate**
   opens the [package map](packages.md) for the saved version.

Both rehearsals use the same eight requests about the pilot, served by v3.
The sample excludes unrelated meetings. [Monitoring](monitoring.md) still
shows the two requests that omitted the required topic. Passing this sample
does not establish how either workflow would handle all traffic.

Open [Launch control](launch-control.md) to see the effect on promotion.
The demo requires eight requests, so v4 is blocked and v5 is ready. In
other workspaces an administrator chooses whether to require a passing
rehearsal for each endpoint. The most recent attempt determines the result,
including an attempt that is still running.

## Start a rehearsal

Open **New rehearsal** and choose an endpoint and a different saved version
of the same [Builder workflow](workflow-builder.md). Filter requests by
verdict or schedule, or search the prompts and run IDs. Select up to ten
distinct requests. Studio shows the latest 100 retained requests across
revisions, including scheduled work. Each recorded side keeps the workflow
version and revision that served it. Completed and failed requests are
eligible when their saved inputs are available. A redacted input or a
snapshot larger than 512 KiB cannot be selected.

Select **Review rehearsal** and check the prompts, version, policy and
number of runs. Until you confirm, Studio only reads data. Starting the
rehearsal runs **only the candidate**. Server agents can send recorded
data to providers, incur charges or repeat external actions. Review data
permissions, tool access and side effects before confirming.

Studio queues the entire selection in one transaction. The maximum size is
the smaller of ten requests and eight times the workspace's active run
limit. If the queue is full, wait for capacity and retry. Pausing an endpoint
blocks new requests through its address. Rehearsals use the ordinary
workspace queue, so pause the workspace to prevent new rehearsals.

You can close Studio and return later. Candidate runs use the normal
[durable run limits and recovery rules](durable-runs.md). **Cancel
rehearsal** stops remaining candidate work. It preserves finished runs and
cannot undo actions already taken.

## Read the evidence

Studio grades both sides with the [monitoring policy](monitoring.md#how-checks-work)
pinned at submission. A later change to that policy or the endpoint revision
marks the evidence stale and preserves the original grading.

| Result | Meaning |
| --- | --- |
| Regression | The recorded request passed and the candidate breached a check. |
| Improvement | The recorded request breached a check and the candidate passed. |
| Still failing | Both breached a check, possibly for different reasons. |
| Output changes | The full retained final outputs differ by agent ID or exact text. The verdicts may still agree. |
| Incomplete | A run was cancelled or its evidence is unavailable. |

An execution failure counts as a breach. A rehearsal passes when every
candidate passes and all paired evidence is available. A changed output
alone does not block a pass. The detail view shows up to 2,000 characters
per final output. Inspect a run for more detail.

Pass rates use only assessed requests. P95 uses the nearest rank among
completed runs, including time in the queue. Total cost sums reported
node costs for assessed runs. It is unavailable when any of those costs is
unknown. The recorded costs are historical. Queuing several candidate runs
at once can affect latency, so review individual timings before drawing
performance conclusions.

### Turn a request into a test

On a completed rehearsal, choose **Create test suite**. If there are
regressions, Studio selects them first. For each request, choose a final
agent and the check you want to preserve, then select **Open draft**.
Review the cases in [Test lab](workflow-tests.md) before saving. A text
check there is case-sensitive and applies to a named agent. Monitoring
checks for required text across final outputs without regard to case.

Saving a test suite copies the chosen prompts and checks into shared
workspace data that can outlive the runs. Remove private values first.
A rehearsal provides additional review evidence. The endpoint still
requires its own eligible report for [promotion](deployments.md#eligibility-and-access).

![Drafting two focused tests from a rehearsal](images/rehearsal-draft.png)

In **Shorter digest**, the two selected requests each get a **Required text**
check on the Digest agent. Keep the draft defaults, choose **Run 2 cases**
and confirm **Save & run tests**. Both checks fail on v4. Change **Workflow
version** to v5 and run both cases again. Both pass. The original suite
remains available alongside this new one.

## Use the Python client

The example below repeats the demo's **Shorter digest** sample on v5.
It submits eight new offline candidate runs. Use it in a fresh demo.

```python
from runefleet.client import FleetClient

fleet = FleetClient("http://127.0.0.1:8000")
source = fleet.rehearsal_source("weekly-digest")
previous = next(
    row for row in fleet.rehearsals().rehearsals if row.name == "Shorter digest"
)
pairs = fleet.rehearsal(previous.id).pairs
ids = [pair.baseline.id for pair in pairs if pair.baseline.id is not None]
candidate = next(v for v in source.versions if v.version == 5)
assert len(ids) == 8 and candidate.available and not candidate.uses_profiles
job = fleet.submit_rehearsal(
    source.endpoint,
    candidate.id,
    ids,
    name="Review the new order",
    expected_revision=source.revision,
    policy_version=source.policy.version,
    request_key="review-order-001",
)
print(job.id)
result = fleet.wait_rehearsal(job.id, timeout=60)
print(result.passes_check, result.candidate.passed, result.regressions)
```

Keep the same request key, selection order and inputs when retrying a lost
response. An intentional new execution needs a fresh key. Use
`fleet.cancel_rehearsal(job.id)` to stop remaining work. A client timeout
does not cancel the underlying runs.

## Check a result in CI

Use the printed ID or copy it from the Studio link.

```sh
runefleet rehearsal REHEARSAL_ID --wait 60 --check --json --html comparison.html
```

The command reads an existing result. With `--check`, exit 0 means the
candidate passed and the result is current. Exit 3 means held, pending or
stale. Treat other nonzero exits as unavailable evidence. The exported JSON
and HTML omit prompts, outputs and rule text. Review names before sharing
a file. For a different origin set `--url` without `/studio`. Supply
`RUNEFLEET_TOKEN` through the environment for [protected workspaces](client.md).

## HTTP API and retention

Paths are relative to `/studio/api`. Viewers can read workspace evidence.
Operators and admins can start and cancel rehearsals.

| Request | Result |
| --- | --- |
| `GET /rehearsals/source/{endpoint}` | Recorded requests, selectable inputs, candidate versions, current revision, policy and selection limit. |
| `GET /rehearsals` | Recent summaries, newest first. Filter by `endpoint` and/or `candidate_id`. Set `limit` from 1 to 30, default 30. `partial` indicates more matching results. |
| `POST /rehearsals` | HTTP 202 with the paired runs. Send `endpoint`, `candidate_id`, ordered `run_ids`, `name`, `expected_revision`, `policy_version` and `request_key`. |
| `GET /rehearsals/{id}` | The original policy, summary and request pairs in selection order. |
| `GET /rehearsals/{id}/brief` | A JSON object with the printable `html` summary. |
| `POST /rehearsals/{id}/cancel` | The updated result. Repeated calls preserve already finished work. |

A changed revision or policy, a request that left the sample, or a reused
key with different inputs or a different operator returns HTTP 409.
Review the latest source before submitting a new plan. A full queue returns
429 and leaves no partial selection. Deleting or expiring a run removes
its side of the comparison. The paired candidate has its own retained
copy of the input. When all linked evidence disappears, the rehearsal
leaves the index and returns 404. Its request key stays reserved.

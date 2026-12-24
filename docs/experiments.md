# Compare two versions in Experiments

An experiment runs the same saved [test cases](workflow-tests.md) on two
versions of one [Builder workflow](workflow-builder.md). It pairs results
by input and trial, even when several runs finish out of order. You can
inspect a regression, repeat the comparison and send a passing candidate
to Test lab without rerunning it.

## Try the offline example

Run `runefleet demo --port 8000` in an environment with the server extra
installed. Open [Experiments](http://127.0.0.1:8000/studio/#experiments).

1. Open **Checklist regression**. All six workflow runs finished, but
   version 2 failed **Remove duplicates**. Select the case, expand the
   failed check and choose **Compare outputs**. The Action list step kept two
   copies of the same instruction and lost the checklist formatting.
2. Return to **All experiments** and open **Restore action items**. The
   same three cases ran twice on v2 and twice on v3. Version 2 passed four
   of six trials. Version 3 passed all six. Select **Improved** and switch
   between **Trial 1** and **Trial 2** to see the fix in both pairs.
3. Choose **Download brief** for a printable summary. Use **Open packages**
   to export the candidate and its tests for a separate workspace.
4. Choose **Create test report → Save report**. This creates a regular
   [Test lab report](workflow-tests.md) from the first candidate trial
   for each case. It starts no new runs and leaves the live endpoint
   unchanged. Use [Deployments](deployments.md) to review a promotion.

![The restored checklist passes all six candidate trials](images/experiments.png)

[Mobile layout](images/experiments-mobile.png) · [Example brief](images/experiment-brief.png)

## Set up a new comparison

Save at least two versions of the same workflow and one suite for that
workflow. Open **Experiments → New experiment**. Choose the baseline you
trust, the candidate you want to evaluate, and a saved test suite.
Choose one to three trials per case. Review the inputs and the exact run
count before confirming.

A four-case suite with three trials on both versions starts 24 independent
runs. By default, a submission fits up to 32 runs. If the workspace has
fewer than four active slots, each slot allows eight runs in the queue.
Admission reserves all trial positions together. A full queue rejects the
whole submission. Wait for capacity or reduce the trial count.

Each version may invoke paid providers, write to memory or call tools.
Check the permissions and potential side effects of both versions. Each
run uses the workspace's own [execution limits](durable-runs.md).
Experiment limits assess the recorded results after execution. They do
not stop spending or enforce a deadline.

The server interleaves baseline and candidate admissions for each case,
then repeats the whole suite. Closing Studio in your browser is safe once
the request has been accepted. Open the experiment link to reconnect.
**Cancel experiment** stops remaining runs and preserves finished work.
It cannot undo an external action. **Run again** opens an editable plan
for a new submission.

## Interpret the result

A trial passes when the workflow completes and every output check passes.
The candidate also needs to meet any optional limits on **each run**.

| Metric | How Studio computes it |
| --- | --- |
| Pass rate | Passed trials divided by completed and failed trials on that side. Pending, cancelled and expired runs are excluded. |
| Pass rate change | Candidate pass rate minus baseline pass rate in percentage points. |
| P95 latency | The nearest-rank 95th percentile of completed execution times, from first worker claim to finish. It includes recovery time and excludes initial queue time. |
| Total tokens | Sum of recorded node token counts for evaluated trials. |
| Total cost | Sum of reported node costs for evaluated trials. Unavailable if any cost is unknown or no trial has been evaluated. |
| Latency limit | Candidate execution time in milliseconds. A missing measurement or a value above the limit fails the trial. |
| Cost limit | Sum of reported candidate node costs in USD. Unknown cost fails this check. Offline text operations report zero. |

Experiment latency excludes initial queue time so you can compare execution
on both versions. [Deployment monitoring](monitoring.md) includes queue time
in the latency experienced by a caller. On small samples, P95 can be the
slowest completed trial. Run representative cases before drawing conclusions.

Studio classifies a case once all its pairs finish. **Improvement** means
the baseline failed and the candidate passed across trials. **Regression**
means the reverse. **Flaky** means a version both passed and failed the same
case in separate trials. It takes precedence over improvement or regression.
**Unchanged** covers both sides passing or both sides failing. The two
outputs may differ even if their verdicts are unchanged.

A candidate passes the experiment only when all its trials pass and all
paired evidence is available. Baseline failures alone do not block a passing
candidate. An unfinished experiment stays pending. A cancellation or expired
trial leaves the comparison incomplete and prevents report creation.

Test lab records one result per case and evaluates output checks. Repeated
trials and performance limits stay with the experiment. A newer suite revision
or a changed server profile can prevent report creation. Run a fresh comparison
against the current versions. Existing reports follow the ordinary
[deployment eligibility rules](deployments.md#eligibility-and-access).

## Use Python and CI

This example starts another comparison in the temporary demo. Keep the
request key and inputs unchanged when retrying a lost reply. Use a distinct
key for an intentional new execution.

```python
from runefleet.client import FleetClient

fleet = FleetClient("http://127.0.0.1:8000")
source = next(
    item for item in fleet.experiments().experiments
    if item.name == "Restore action items"
)
job = fleet.submit_experiment(
    source.baseline_id,
    source.candidate_id,
    suite_id=source.suite_id,
    suite_version=source.suite_version,
    name="Check candidate latency",
    repeats=2,
    max_latency_ms=5000,
    max_cost_usd=0.02,
    request_key="check-001",
)
print(job.id)
result = fleet.wait_experiment(job.id, timeout=60)
print(result.verdict, result.candidate.pass_pct, result.reasons)
```

Use the experiment ID printed above or copy the 32-character ID from the
Studio link. The following command waits up to 60 seconds, writes an
offline brief and emits a JSON summary.

```sh
runefleet experiment EXPERIMENT_ID --wait 60 --json --html comparison.html --check
```

With `--check`, a passing result exits 0. A pending or held result exits 3.
Treat any other nonzero exit as unavailable evidence. A client timeout
leaves the underlying runs in the queue or in progress. Set `--url` to the
Studio origin without `/studio` and supply `RUNEFLEET_TOKEN` through the
environment for shared workspaces. JSON and HTML summaries omit prompts,
expected values and raw outputs. Check experiment, suite and case names
before sharing a file.

## HTTP API and retention

Paths are relative to `/studio/api`. Viewers can read all experiment
evidence in their workspace. Operators and admins can submit, cancel and
create reports. The POST body for a new experiment uses the same field names
as the Python method, including `baseline_id` and `candidate_id` for the
two workflow version IDs.

| Request | Result |
| --- | --- |
| `GET /experiments` | Up to 30 recent summaries and the workspace limit on runs per submission. |
| `POST /experiments` | HTTP 202 with all paired positions and run IDs. |
| `GET /experiments/{id}` | Current results in suite order with one array of trials per side. |
| `GET /experiments/{id}/brief` | A JSON object containing the printable `html` summary. |
| `POST /experiments/{id}/cancel` | Cancels unfinished runs. A retry leaves finished results unchanged. |
| `POST /experiments/{id}/report` | HTTP 201 with the saved `report_id`. A retry returns the same report. |

The server grades the full recorded text after redaction. Each check
includes up to 2,000 characters of actual output, with `truncated` set
when more is available. Inspect the underlying run to see the saved text.
Deleting or expiring a run removes its evidence and preserves the positions
of other trials. When all evidence expires, Studio hides the experiment
and returns HTTP 404. Its request key remains reserved. A key reused for
different inputs or by another operator in the same workspace returns 409.

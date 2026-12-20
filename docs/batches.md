# Run a workflow across a dataset

[Desktop preview](images/batches.png) · [Mobile preview](images/batches-mobile.png) · [Python client](client.md)

Each input gets a separate [durable run](durable-runs.md) on **one saved workflow version**. Studio keeps results in input order, even when the workers finish out of order. The server continues after you close your browser.

## Try four offline runs

Start Studio with `runefleet studio` and open [Batches](http://127.0.0.1:8000/studio/#batches/new/starter-0). You can also choose a workflow in Command center and select **Run batch**.

1. Choose **Meeting digest · Starter** and select **Use example**. The four lines represent four independent meetings.
2. Choose **Review batch**. Check the workflow, number of prompts and agent count before confirming. **Save & start 4 runs** saves a new copy of the starter in [Builder](workflow-builder.md) and sends the four prompts to its first version. For an existing saved version, the button reads **Start 4 runs**.
3. Expand a result to inspect its input and final output. **Open run** shows the intermediate stages and lets you [replay](run-replay.md) a finished run. Bookmark the batch URL or return through **Recent batches**.
4. Once all rows have finished, download **JSON** or **CSV**. The status filter changes the on-screen list. Both downloads include every row.
5. Choose **Reuse inputs** for an editable copy of the prompts. You can choose another workflow version before reviewing the new batch. Starting it creates new runs and can incur new charges.

## Bring your own inputs

Paste text or select **Import file** for a UTF-8 file up to 1 MiB. Pick the corresponding format in the editor. The browser extracts prompts before submission. The original filename and unused fields stay in the browser.

| Format | Input |
| --- | --- |
| Lines | One prompt per nonblank line. |
| CSV | A header with exactly one `prompt` column. Quote cells containing commas or line breaks. Double any literal quote inside a quoted cell. |
| JSON | An array of strings or objects with a string `prompt` field. Use this format to preserve multiline inputs. |

For example, save these lines as `meetings.csv`.

```csv
team,prompt
design,"Share the revised screens, then book a review."
engineering,"Check the staging build. Assign an owner."
```

Both rows will run. Only the prompt text goes into each run. Repeated prompts intentionally create separate runs. Each prompt must contain 1–4,000 characters, including some non-whitespace text. Use a batch name of up to 80 characters.

The default limit is 32 rows. A workspace with fewer than four active slots accepts up to eight rows per slot. Jobs share the queue with all other runs. If the entire batch cannot fit, Studio rejects it before starting any row. Retry after capacity frees up. A starter saved before this rejection stays in Builder.

## Progress, safety and retention

- All workspace members can read batches. Operators and admins can start or cancel them. Workspace pauses and run limits apply. Each [server agent](agent-profiles.md) can access external services. Budget limits apply separately to each run, so review the total row count before submitting.
- The queue admits all rows together. Each run succeeds or fails independently. **Cancel batch** stops queued and running rows and preserves finished results. Cancellation cannot undo a remote request. See [worker recovery and side effects](durable-runs.md#recovery-and-side-effects).
- If a response is lost, select **Retry batch** in the same dialog. It reuses the request key. After a reload, check **Recent batches** before starting another submission.
- Keep sensitive data out of names and prompts. The server rejects recognized secret patterns and configured sensitive values before admission. Prompts and outputs are visible to your workspace. The result view reads from the run journal. Deleted or expired rows show as **Expired** and keep their positions. When all rows expire, the batch leaves the list. The request key remains reserved to prevent accidental resubmission.
- CSV includes the prompt, status, run ID, workflow version ID, duration, token count, available cost estimate and one output column per final node. Studio quotes cells and prefixes potential spreadsheet formulas with an apostrophe. JSON preserves the original text from the journal, including any server redactions.

## Use the API

The [Python client](client.md#process-several-inputs) supports submission, polling and cancellation. For HTTP, use the paths below relative to `/studio/api`. Protected workspaces require the same credentials as the [run API](durable-runs.md#submit-reconnect-and-cancel).

| Method and path | Response |
| --- | --- |
| `GET /batches` | The workspace row `limit` and up to 30 recent `batches` with counts by status. |
| `POST /batches` | HTTP 202 with a batch ID and ordered rows. |
| `GET /batches/{id}` | Current batch, including each row's `run_id`, status, prompt and available final outputs. |
| `POST /batches/{id}/cancel` | Updated batch after cancelling outstanding runs. Repeating it leaves finished rows unchanged. |

Choose a published Builder workflow ID from `GET /studio/api/workflows` and replace the placeholder below.

```sh
workflow_id=REPLACE_WITH_SAVED_WORKFLOW_ID
curl --fail-with-body http://127.0.0.1:8000/studio/api/batches \
  -H 'Content-Type: application/json' \
  -d "{\"workflow_id\":\"$workflow_id\",\"name\":\"Pilot\",\"prompts\":[\"Book the demo.\",\"Send the recap.\"],\"request_key\":\"pilot-001\"}"
```

Use a distinct `request_key` of 1–160 characters without whitespace for each batch in a workspace. Retry the same request with the same key and user to recover the original runs. Reusing a key with a different name, user, prompt sequence or workflow returns HTTP 409. A full queue returns HTTP 429. Poll until both `queued` and `running` reach zero, then check individual outcomes.

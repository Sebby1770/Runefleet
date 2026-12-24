# Move a workflow and its tests between workspaces

A Runefleet package is a UTF-8 JSON file with one saved [Builder](workflow-builder.md)
definition and, optionally, one revision of a [Test lab](workflow-tests.md) suite.
Use the file to review a change in Git, run tests offline, or copy the workflow
into another Studio workspace.

## Start with an offline example

Studio includes three packages. Each has a sample input and three test cases.
Choose a starter in [Import package](http://127.0.0.1:8000/studio/#packages/import),
review its checks, then import a copy to edit it in Builder. No model
credentials are needed.

| Package | What to try |
| --- | --- |
| [Support handoff](../runefleet/starters/support-handoff.runefleet.json) | Preserve a reply deadline and count repeated symptoms across a support thread. |
| [Launch review](../runefleet/starters/launch-review.runefleet.json) | Turn release tasks into a new checklist and compare the line counts before and after merging duplicates. |
| [Editorial brief](../runefleet/starters/editorial-brief.runefleet.json) | Merge repeated paragraphs, choose up to three sentences and inspect the word count for the resulting draft. |

From a source checkout, try a starter directly.

```sh
runefleet package test runefleet/starters/support-handoff.runefleet.json
```

## Review and download the example

1. Start `runefleet demo --port 8000` with the server extra installed.
   Open [Packages](http://127.0.0.1:8000/studio/#packages).
2. Select **Meeting digest**. Set **Version to export** to v3 and **Compare
   with** to v2. The map marks the changed agents and their downstream
   consumers. Select **Action list** to inspect the restored checklist operation.
3. In **Include tests**, choose **Meeting essentials**. Inspect the prompts and
   expected outputs in **Tests**, then choose **Download package**. The
   comparison only affects the preview. The file contains the selected v3
   definition and tests.
4. To reproduce the regression, rename the file to `candidate.runefleet.json`,
   download v2 with the same suite and rename that file to
   `baseline.runefleet.json`. In the download directory run the following
   commands with the Runefleet SDK installed.

```sh
runefleet package validate candidate.runefleet.json
runefleet package diff baseline.runefleet.json candidate.runefleet.json
runefleet package test candidate.runefleet.json --json
runefleet package test baseline.runefleet.json
```

The candidate passes all three cases. The final command exits 1 because v2
keeps duplicate actions. To inspect the paired results in Studio, open the
**Restore action items** [experiment](experiments.md) in the demo.

![Version impact map with the changed checklist agent and its field comparison](images/packages.png)

[Mobile layout](images/packages-mobile.png)

## Use the file in CI

The core Python install is sufficient for the three commands. They read local
files directly. No Studio, provider credentials or server agents are needed.

| Command | What it checks |
| --- | --- |
| `package validate FILE` | Checks the format, graph, test cases and references. Lists required profile revisions and whether offline tests are available. |
| `package diff BEFORE AFTER` | Compares agents by stable ID and cases by name. Lists additions, removals and changed fields, including the order of connections. Use `--check` to exit 1 on any difference. |
| `package test FILE` | Runs each case in a fresh graph using built-in operations. Reports case and check counts, with the agent ID, condition and reason for each failed check. |

Add `--json` to any command for structured output. Exit 0 means the command
succeeded. Exit 1 means a test failed or a checked diff found a change.
Exit 2 means the file or operation is invalid, including a test request for a
package without a suite or with server profiles. A plain diff succeeds even
when it finds changes. Formatting and JSON object key order do not affect
comparisons.

For a CI job, check in the proposed package, install the core SDK from this
checkout, and run `runefleet package test candidate.runefleet.json --json`.
A package can change both the workflow and the expected results. Review test
changes alongside agent edits before accepting the candidate.

## Import into another Studio

Choose **Packages → Import package**, select a file and choose **Preview
package**. Preview sends the file to the destination Studio for validation.
Check the sample input, notes, tests and required [profile
revisions](agent-profiles.md). If a profile is missing, the host must make the
exact revision available in the target workspace before import.

Choose a new workflow name and select **Import as new workflow**.
Studio creates version 1 of a new Builder workflow and version 1 of the
included suite in a single transaction. It leaves existing versions, schedules
and deployments untouched. Open the new workflow in **Test lab** to collect
fresh evidence before deploying. Preview and import do not execute agents.
Running a workflow later can call tools or incur provider charges.

A workspace viewer can preview, compare and export packages. Operators and
admins can import them. If the response is lost, retry the same request in the
same form. The server returns the original copy. After reloading the page,
check Builder for an existing copy before starting another import.

## Use the Python SDK

```python
from pathlib import Path
from runefleet.client import FleetClient
from runefleet.packages import WorkflowPackage

source = FleetClient("http://127.0.0.1:8000")
endpoint = source.deployment("weekly-digest").deployment
preview = source.export_package(
    endpoint.workflow_id,
    suite_id=endpoint.suite_id,
    suite_version=endpoint.suite_version,
)
path = Path("digest.runefleet.json")
path.write_text(preview.package.to_json(), encoding="utf-8")
package = WorkflowPackage.load(path)
print(package.run_tests()["passed"])
```

With a second Studio running on port 8001, continue in the same Python session.

```python
target = FleetClient("http://127.0.0.1:8001")
review = target.preview_package(package, name="Digest copy")
if review.summary.can_import:
    saved = target.import_package(package, name="Digest copy", request_key="copy-digest-001")
    print(saved.workflow.id, saved.suite.id if saved.suite else None)
```

Use a fresh request key for each logical copy. Retrying the same key with
different content or a different effective name returns HTTP 409. Keys are
scoped to the workspace and the importing user. A preview checks profile
availability. Permission to save is checked separately at import time.

## File format and data boundaries

Files are limited to 4 MiB. The top-level format is
`"runefleet.workflow/v1"` and the engine revision is `"transforms-v1"`.
The `definition` field is the portable Builder definition. The optional
`suite` field contains a name and cases, or `null`. The reader rejects unknown
fields, duplicate JSON keys, invalid graphs, unsupported versions and checks
that refer to missing nodes. If an older suite references a removed agent,
choose **Workflow only** or update the suite.

The file can include names, prompts, output notes, test cases, expected
values and profile IDs and revisions. Review these before sharing. The
reader rejects recognized credential patterns. Studio also checks configured
redactions. These checks cannot identify every confidential value. Credentials
and factory code are never required in the file. Run results, deployment
history, incident notes, authors and workspace identifiers are outside the
format. A profile reference identifies a dependency supplied by the host.
It does not guarantee equivalent behavior across hosts.

All routes below are relative to `/studio/api`. For shared workspaces use
[Studio authentication](client.md).

| Request | Response |
| --- | --- |
| `GET /packages/starters` | Returns a list of `starters`, each with a `slug`, `package` and `summary`. Studio omits entries that match configured redactions. |
| `GET /packages/export?workflow_id=…` | The portable `package` and a `summary`. Add both `suite_id` and `suite_version` to include a suite from this workflow. |
| `POST /packages/preview` | Send the original JSON string in `content` and optional `name`. Returns the package and summary, including profile availability and final outputs. |
| `POST /packages/diff` | Send two JSON strings in `before` and `after`. Returns `changed` and a list of `changes`. |
| `POST /packages/import` | Send the preview fields plus `request_key`. HTTP 201 returns the new `workflow` and optional `suite` entries. |

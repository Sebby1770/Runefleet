# Workspace activity

Use **Activity** to reconstruct a change before a launch or investigation. Any Studio viewer can open `/studio/#activity`. The server chooses the workspace from the signed-in identity. Reading the timeline and exporting its metadata leave deployments and runs unchanged.

![Workspace events over time with an endpoint rule change selected](images/activity.png)

[Mobile preview](images/activity-mobile.png) · [Launch control](launch-control.md)

## Trace a deployment

1. Start `runefleet demo --port 8000` and open [Activity for weekly-digest](http://127.0.0.1:8000/studio/#activity/endpoint/weekly-digest). This link applies the same endpoint filter as choosing **weekly-digest** in Activity.
2. Choose **Deployment** under **All families**. Select a **Version promoted** event to see who changed the endpoint and when. **Open deployment** shows its revision history. A promotion records the resulting revision, so look there for the version and test report.
3. Switch back to **All families**. Find a nearby policy update or launch review. Use **Open monitoring** to check current incidents, or **Open launch control** to inspect the release evidence. Historical links open the corresponding Studio view with your current access.
4. Select a chart bar to narrow the timeline. Activate it again to clear the interval. Use Tab and Enter to move between occupied intervals and select one. **Fit activity** stretches the chart over the visible history in the chosen window. Turn it off to include idle time before and after the recorded changes.
5. Choose **Export JSON** for every matching event in the current sample, including events on pages you have not opened. The file carries the workspace, observation time, window, selected interval if any, count, sample limit indicator and public event metadata. Keep it with the same care as workspace audit data.

The timeline shows local dates and times. Event details include a UTC timestamp. The newest events appear first. **Refresh activity** advances the window. Choosing another duration also starts a new window. Text search, actor, family, action and endpoint filters apply together. Changing those filters clears the selected interval.

## What the history covers

Activity reads Studio's existing audit log. A record describes an action at the time it was logged. A submitted run can later fail, and an approved proposal still needs a separate promotion. Check run details and launch evidence for the outcome.

| Family | Meaning of a typical subject |
| --- | --- |
| `deployment` | `weekly-digest@2` names revision 2. An invocation appends `/RUN_ID`. |
| `health` | `weekly-digest@3` names monitoring policy version 3. This number is independent of the deployment revision. |
| `launch` | `weekly-digest@2/REPORT_ID` names a report considered against live revision 2. Rule changes omit the report ID. |
| `run`, `schedule`, `rehearsal` | The subject identifies the resource. Dispatch records also identify the occurrence and run. |

Endpoint filtering matches exact names for deployment, health and launch actions. It also includes related runs, schedules and rehearsals when the stored records still establish the connection. One invocation can produce both an endpoint event and a run event. A test, blueprint or review may serve several endpoints and does not inherit an endpoint solely from a workflow version.

Only audit metadata is queried. Activity skips associated restricted workflows, applies Studio redactions before filtering and omits links that would reveal a redacted subject or endpoint. It does not fetch prompts, model outputs, review notes, policies or test values. A record can outlive a linked resource, and deletion or expiry can remove the link. Subject IDs and actor names are still sensitive. Keep search terms free of secrets because HTTP request logs may contain the query string.

## CLI and Python

With the demo running on the default port, save up to 200 matching events.

```sh
runefleet activity --endpoint weekly-digest --hours 24 --limit 200 --json > activity.json
```

For a shared workspace set `RUNEFLEET_TOKEN` and pass `--url` with the Studio origin. The CLI follows server pages up to the selected limit. In JSON, `more` means there are further matches in the sample. `partial` means the underlying audit window exceeded the sample size.

Use the Python client for explicit pagination. Keep the same filters and observation time while reading pages.

```python
from runefleet.client import FleetClient

fleet = FleetClient("http://127.0.0.1:8000")
page = fleet.activity(endpoint="weekly-digest", hours=24)
while True:
    for event in page.events:
        print(event.at, event.actor, event.action, event.subject)
    if page.next_before is None:
        break
    page = fleet.activity(
        endpoint="weekly-digest", hours=24,
        as_of=page.as_of, before=page.next_before,
    )
```

## HTTP contract

`GET /studio/api/activity` returns the same viewer-scoped metadata. All parameters are optional.

| Parameter | Behavior |
| --- | --- |
| `hours` | 24, 168 (default), 720 or 2160. Retention can shorten the available history. |
| `limit` | 1–100 events per page, default 40. |
| `before`, `as_of` | Pass the preceding page's `next_before` and `as_of` to continue. `as_of` is Unix time in seconds, capped at server time. A missing or no longer matching cursor returns HTTP 409. Refresh to recover. |
| `family`, `actor`, `action`, `endpoint` | Exact matches against visible metadata. A family is the part of an action before the first dot. |
| `q` | Up to 160 characters. Each whitespace-separated term must match somewhere in the action, actor, subject or endpoint. Matching ignores case. |
| `bucket` | Zero-based interval, oldest first. Each interval includes its start. The final interval also includes its end. |
| `fit` | Defaults to false in the API and true in Studio. When the sample spans at least one second, true fits the intervals to its earliest and latest visible timestamps. |

The server considers the latest 2,000 audit entries in the retained window **before** applying filters. If `partial` is true, a narrower period or an earlier `as_of` can help investigate older changes. `sampled` and filter choices describe the visible sample before filtering. Histograms contain 24, 28, 30 or 30 intervals respectively. Their counts reflect all filters except `bucket`, so neighbouring intervals remain comparable. `total` includes the selected interval filter. `next_before` is null on the final page.

Results sort by timestamp and then event ID, both descending. Reusing `as_of` excludes newer timestamps as you page. Live access, linked records and retention still apply on every request. This view is bounded and does not replace an external audit archive.

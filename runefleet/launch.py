"""Read-only checks and offline decision records for workflow promotions."""

from __future__ import annotations

import argparse
import json
import os
from html import escape
from pathlib import Path
from typing import Any

from .client import ActivityEvent, FleetClient, LaunchPreflight
from .status import _name, _utc


def _safe(text: str) -> str:
    return escape(_name(text))


def _client(args: argparse.Namespace) -> FleetClient:
    return FleetClient(args.url, token=os.environ.get("RUNEFLEET_TOKEN") or None)


def _summary(plan: LaunchPreflight) -> dict[str, Any]:
    """Allowlist output fields. Do not include review text, operator identities or write tokens."""
    job, review = plan.rehearsal, plan.review
    return {
        "as_of": plan.as_of,
        "endpoint": plan.endpoint,
        "revision": plan.deployment.revision,
        "paused": plan.deployment.paused,
        "current_version": plan.deployment.workflow_version,
        "candidate_version": plan.candidate.workflow_version,
        "report_id": plan.candidate.report_id,
        "suite_version": plan.candidate.suite_version,
        "checks_passed": plan.candidate.checks_passed,
        "checks_total": plan.candidate.checks_total,
        "rules_version": plan.rules.version,
        "policy_version": plan.policy_version,
        "rehearsal": None
        if job is None
        else {
            "id": job.id,
            "status": job.status,
            "stale": job.stale,
            "passed": job.candidate.passed,
            "total": job.total,
            "regressions": job.regressions,
        },
        "review_status": review.status if review else None,
        "affected_schedules": len(plan.schedules),
        "checks": [check.model_dump() for check in plan.checks],
        "verdict": plan.verdict,
        "expires_at": plan.expires_at,
    }


_VERDICT = {
    "ready": "Ready to promote",
    "review": "Review required",
    "blocked": "Promotion blocked",
}
_LABELS = {"pass": "Passed", "hold": "Blocked", "pending": "Pending", "optional": "Optional"}


def _next(plan: LaunchPreflight) -> str:
    if plan.verdict == "review":
        if plan.review and plan.review.status == "pending":
            return "An independent reviewer must decide on this request before promotion."
        return "Request independent approval for the current evidence in Launch control."
    if plan.verdict == "blocked":
        return "Resolve the blocked checks and review a fresh preflight before promoting."
    if plan.deployment.paused:
        return "An operator can promote this version. The endpoint will stay paused."
    return "An operator can promote this version. The endpoint still serves the current workflow."


_CSS = """
*{box-sizing:border-box}body{margin:0;background:#eef0f8;color:#21233e;font:15px/1.5 system-ui}
main{max-width:900px;margin:22px auto;background:#fff;border-radius:18px;overflow:hidden;overflow-wrap:anywhere}
header{padding:30px 36px;color:white;background:linear-gradient(120deg,#221e46,#342c69 52%,#174b59)}
header small{color:#d4d2fa;text-transform:uppercase;letter-spacing:.1em;font-size:12px;font-weight:700}
p,h1,h2{margin:0}h1{font-size:2.1em;letter-spacing:-.04em;margin:10px 0 2px}header p{color:#e4e5ff}
.route,section,article,footer{display:grid;align-items:center;gap:18px}
.route{grid-template-columns:1fr auto 1fr;margin-top:22px}.route div{border:1px solid #ffffff54;
background:#ffffff0d;border-radius:12px;padding:14px 18px}.route b{display:block;font-size:1.35em}
section{grid-template-columns:repeat(3,1fr);margin:25px 36px}section b{display:block;font-size:1.55em}
section span,footer,article p{color:#545c77}section div+div{border-left:1px solid #dee1ed;padding-left:18px}
aside{border-left:4px solid #7973e6;background:#f2f3fe;margin:0 36px 23px;padding:15px 20px;border-radius:6px}
aside.ready{border-color:#1c927a;background:#effaf5}aside.blocked{border-color:#c65238;background:#fff3ec}
h2{font-size:1.2em;letter-spacing:-.02em}article{margin:0 36px;padding:15px 0;
grid-template-columns:108px 1fr;border-top:1px solid #e0e4ef}article p{font-size:.93em}
i{justify-self:start;font:650 .86em system-ui;background:#eef0f6;padding:5px 11px;border-radius:15px;color:#4b516b}
.pass{color:#106951;background:#dff8ef}.hold{color:#9e2934;background:#ffe7ee}
.pending{background:#fff0cd;color:#805300}footer{margin:10px 36px 0;padding:18px 0 27px;
border-top:1px solid #dfe2eb;font-size:.83em;gap:7px}code{font-size:1em}
@media(max-width:570px){main{margin:0;border-radius:0}body{font-size:14px}header{padding:22px 16px}
aside,section,article,footer{margin-left:16px;margin-right:16px}section{grid-template-columns:1fr;gap:8px}
section div+div{border:0;padding:0}section div{display:flex;justify-content:space-between;align-items:center}
article{grid-template-columns:1fr;gap:6px}.route{gap:6px}.route div{padding:12px}.route b{font-size:1.15em}}
@page{margin:13mm}@media print{body{background:white;font-size:10pt}main{margin:0}
header,aside,i{print-color-adjust:exact}header,aside,article,footer{break-inside:avoid}}
"""


def render_brief(plan: LaunchPreflight) -> str:
    """Produce a standalone, script-free promotion brief from one preflight snapshot."""
    current, candidate, job = plan.deployment, plan.candidate, plan.rehearsal
    state = "Paused" if current.paused else "Serving"
    evidence = "—" if not job else f"{job.candidate.passed}/{job.total}"
    tests = f"{candidate.checks_passed}/{candidate.checks_total}"
    checks = "".join(
        f'<article><i class="{item.status}">{_LABELS[item.status]}</i><div>'
        f"<b>{_safe(item.label)}</b><p>{_safe(item.message)}</p></div></article>"
        for item in plan.checks
    )
    stale = " · Outdated" if job and job.stale else ""
    expiry = f" · Evidence expires {_utc(plan.expires_at)}" if plan.expires_at else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{_safe(plan.endpoint)} · Launch control</title><style>{_CSS}</style></head>
<body><main><header><small>Runefleet &nbsp; / &nbsp; Launch control · {_utc(plan.as_of)}</small>
<h1>{_safe(plan.endpoint)}</h1><p>{_safe(candidate.workflow_name)} · Revision {current.revision}</p>
<div class="route"><div>{state}<b>Version {current.workflow_version}</b></div>
<span aria-hidden="true">→</span><div>Candidate<b>Version {candidate.workflow_version}</b></div></div></header>
<section><div><span>Test checks passed</span><b>{tests}</b></div>
<div><span>Rehearsal passes{stale}</span><b>{evidence}</b></div>
<div><span>Schedules affected</span><b>{len(plan.schedules)}</b></div></section>
<aside class="{plan.verdict}"><h2>{_VERDICT[plan.verdict]}</h2><p>{_next(plan)}</p></aside>
{checks}<footer><div>Launch rules v{plan.rules.version} · Monitoring v{plan.policy_version}
 · Suite v{candidate.suite_version}{expiry}</div><div>Report <code>{_safe(candidate.report_id)}</code></div>
<p>This snapshot records a decision point. Promotion rechecks the evidence and requires an explicit
operator action. Review affected schedules after a revision change.</p></footer></main></body></html>"""


def _launch(args: argparse.Namespace) -> int:
    plan = _client(args).preflight(args.endpoint, args.report_id)
    if args.html:
        args.html.write_text(render_brief(plan), encoding="utf-8")
    if args.json:
        print(json.dumps(_summary(plan), allow_nan=False))
    else:
        print(
            f"{_name(plan.endpoint)} · v{plan.deployment.workflow_version} → "
            f"v{plan.candidate.workflow_version} · {_VERDICT[plan.verdict]}"
        )
        for check in plan.checks:
            print(f"{_LABELS[check.status]:10} {_name(check.label)} · {_name(check.message)}")
        print(_next(plan))
    return 3 if args.check and plan.verdict != "ready" else 0


def _activity(args: argparse.Namespace) -> int:
    fleet = _client(args)
    before = as_of = None
    seen: set[int] = set()
    events: list[ActivityEvent] = []
    while True:
        page = fleet.activity(
            hours=args.hours,
            limit=min(100, args.limit - len(events)),
            before=before,
            as_of=as_of,
            endpoint=args.endpoint,
            family=args.family,
            actor=args.actor,
            action=args.action,
            q=args.search,
        )
        events.extend(page.events)
        if page.next_before is None or len(events) >= args.limit:
            break
        # Events are ordered by timestamp. IDs act as opaque cursors and can increase.
        if not page.events or page.next_before in seen:
            raise ValueError("The activity cursor did not advance.")
        seen.add(page.next_before)
        before, as_of = page.next_before, page.as_of

    if args.json:
        print(
            json.dumps(
                {
                    "as_of": page.as_of,
                    "hours": page.hours,
                    "partial": page.partial,
                    "total": page.total,
                    "more": page.next_before is not None,
                    "events": [event.model_dump() for event in events],
                },
                allow_nan=False,
            )
        )
    else:
        for event in events:
            print(
                f"{_utc(event.at)}  {_name(event.actor)}  {_name(event.action)}  {_name(event.subject)}"
            )
        scope = " · limited to recent events" if page.partial else ""
        print(f"{len(events)} of {page.total} matching events{scope}")
    return 0


def _options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000",
        help="Studio origin. Use RUNEFLEET_TOKEN for shared workspaces.",
    )
    parser.add_argument("--json", action="store_true", help="Write JSON to standard output")


def configure_launch(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("endpoint", help="Existing deployment name")
    parser.add_argument("report_id", help="Test lab report for the proposed workflow version")
    _options(parser)
    parser.add_argument("--html", type=Path, metavar="FILE", help="Write a printable offline brief")
    parser.add_argument("--check", action="store_true", help="Exit 3 unless the preflight is ready")
    parser.set_defaults(func=_launch)


def _limit(value: str) -> int:
    n = int(value)
    if not 1 <= n <= 2000:
        raise argparse.ArgumentTypeError("Choose a limit between 1 and 2000.")
    return n


def configure_activity(parser: argparse.ArgumentParser) -> None:
    _options(parser)
    parser.add_argument("--hours", type=int, choices=[24, 168, 720, 2160], default=168)
    parser.add_argument(
        "--limit", type=_limit, default=40, help="Maximum number of events (1–2000)"
    )
    for name in ["endpoint", "family", "action", "actor", "search"]:
        parser.add_argument("--" + name, help="Filter events by " + name)
    parser.set_defaults(func=_activity)

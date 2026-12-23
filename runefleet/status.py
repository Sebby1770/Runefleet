"""Read-only workspace reports shared by the command line and Studio."""

from __future__ import annotations

import argparse
import os
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from .client import EndpointStatus, FleetClient, ScheduleStatus, StatusReport


def _name(value: str) -> str:
    return "".join(char if char.isprintable() else " " for char in value)


def summarize(health: dict, schedules: dict) -> StatusReport:
    """Project the two indexes onto an explicit allowlist. Never copy run or policy data."""
    endpoints = []
    for item in health["endpoints"]:
        issue = item["incident"] or {}
        endpoints.append(
            EndpointStatus(
                name=_name(item["name"]),
                revision=item["revision"],
                paused=item["paused"],
                health=item["health"],
                total=item["total"],
                passed=item["passed"],
                breached=item["breached"],
                p95_ms=item["p95_ms"],
                partial=item["partial"],
                incident=issue.get("status"),
                unresolved=issue.get("count", 0),
            )
        )
    pending = [
        ScheduleStatus(
            name=_name(plan["name"]),
            endpoint=_name(plan["endpoint"]),
            revision=plan["revision"],
            status=plan["status"],
            next_at=plan["next_at"] if plan["status"] == "scheduled" else None,
            dispatched=plan["dispatched"],
            max_runs=plan["max_runs"],
        )
        for plan in schedules["schedules"]
        if plan["status"] not in ("completed", "stopped")
    ]
    pending.sort(key=lambda p: (p.status != "blocked", p.next_at or float("inf")))
    return StatusReport(
        as_of=health["as_of"],
        partial=health["partial"],
        enabled=schedules["enabled"],
        unresolved=sum(e.incident is not None for e in endpoints),
        blocked=sum(p.status == "blocked" for p in pending),
        endpoints=sorted(endpoints, key=lambda e: (e.incident is None, e.name)),
        schedules=pending,
    )


def _utc(t: float | None) -> str:
    return (
        "—" if t is None else datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    )


def _tables(report: StatusReport) -> list[tuple[str, list[str], list[list[str]]]]:
    endpoints = []
    for e in report.endpoints:
        state = f"{e.incident} ({e.unresolved})" if e.incident else e.health
        endpoints.append(
            [
                f"{e.name} · r{e.revision}",
                state + (" · paused" if e.paused else ""),
                str(e.total) + ("+" if e.partial else ""),
                f"{e.passed} / {e.passed + e.breached}",
                "—" if e.p95_ms is None else f"{e.p95_ms:,.1f} ms",
            ]
        )
    schedules = [
        [
            p.name,
            f"{p.endpoint} · r{p.revision}",
            p.status,
            f"{p.dispatched} / {p.max_runs}",
            _utc(p.next_at),
        ]
        for p in report.schedules
    ]
    return [
        ("Endpoint checks", ["Endpoint", "Status", "Requests", "Passed", "P95 latency"], endpoints),
        ("Pending schedules", ["Schedule", "Endpoint", "Status", "Sent", "Next run"], schedules),
    ]


def _notes(report: StatusReport) -> list[str]:
    notes = []
    if report.partial:
        notes.append("Partial coverage. Other endpoints are outside the index.")
    if not report.enabled:
        notes.append("Unattended dispatch is disabled for this identity provider.")
    notes.append(
        "Up to 100 recent requests per endpoint across revisions. Pass counts exclude active and cancelled runs. P95 uses completed runs."
    )
    return notes


def render_html(report: StatusReport) -> str:
    """Produce a standalone, printable file without scripts, links or network requests."""
    verdict = "Review needed" if report.needs_attention else "No unresolved alerts"
    parts = [
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Runefleet · Workspace status</title>
<style>
*{{box-sizing:border-box}}body{{background:#f6f7fb;color:#201f39;font:15px/1.5 system-ui;margin:0}}
main{{max-width:1060px;margin:auto;padding:4vw 3vw}}
header{{background:linear-gradient(115deg,#17162e,#39326c);color:white;padding:26px;border-radius:18px}}
h1,h2,p{{margin:0}}h1{{font-size:clamp(24px,4vw,38px);letter-spacing:-.045em}}
h2{{font-size:18px;margin:28px 0 10px}}header p{{color:#d8d7ff}}
small,th{{font-size:12px;text-transform:uppercase;letter-spacing:.06em;font-weight:650}}
section{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:16px 0}}
article,div{{background:white;border:1px solid #dedfeb;border-radius:12px;overflow:hidden}}
article{{padding:14px 18px}}b{{font-size:24px;display:block}}
table{{border-collapse:collapse;text-align:left;width:100%;font-variant-numeric:tabular-nums}}
th,td{{padding:14px;overflow-wrap:anywhere}}th{{background:#efeffa}}
tr+tr{{border-top:1px solid #e8e8f5}}tr{{break-inside:avoid}}
td:first-child{{font-weight:650}}.alert{{color:#a33326;background:#fff5ec}}
footer{{color:#545470;font-size:13px;margin:22px 0}}
@media(max-width:670px){{section{{gap:5px}}article{{padding:8px;font-size:12px}}
thead{{display:none}}td{{display:flex;justify-content:space-between;gap:12px;text-align:right;padding:6px 12px}}
td:before{{content:attr(data-title);font-size:13px;font-weight:500}}tr{{display:block;padding:6px 0}}table,tbody{{display:block}}}}
@media print{{body,header{{background:white;color:#201f39}}header p{{color:#545470}}header,main{{padding:0}}div{{overflow:visible}}}}
</style></head><body><main>
<header><small>Runefleet &nbsp; / &nbsp; Workspace status</small><h1>{verdict}</h1>
<p>{_utc(report.as_of)}</p></header>
<section><article>Endpoints<b>{len(report.endpoints)}</b></article>
<article>Unresolved incidents<b>{report.unresolved}</b></article>
<article>Blocked schedules<b>{report.blocked}</b></article></section>"""
    ]
    for title, headers, rows in _tables(report):
        parts.append(f"<h2>{title}</h2><div><table><thead><tr>")
        parts.extend(f'<th scope="col">{heading}</th>' for heading in headers)
        parts.append("</tr></thead><tbody>")
        for row in rows:
            state = row[headers.index("Status")]
            alert = state.startswith(("open", "acknowledged", "blocked"))
            parts.append('<tr class="alert">' if alert else "<tr>")
            parts.extend(
                f'<td data-title="{heading}">{escape(cell)}</td>'
                for heading, cell in zip(headers, row, strict=True)
            )
            parts.append("</tr>")
        if not rows:
            parts.append('<tr><td colspan="5">None in this workspace</td></tr>')
        parts.append("</tbody></table></div>")
    parts.append("<footer>" + "".join(f"<p>{note}</p>" for note in _notes(report)) + "</footer>")
    return "".join(parts) + "</main></body></html>"


def main(args: argparse.Namespace) -> int:
    client = FleetClient(
        args.url, token=os.environ.get("RUNEFLEET_TOKEN") or None, timeout=args.timeout
    )
    report = client.status()
    if args.html:
        args.html.write_text(render_html(report), encoding="utf-8")
    if args.json:
        print(report.model_dump_json())
    else:
        print(f"Runefleet · {_utc(report.as_of)}")
        print(f"Unresolved incidents  {report.unresolved}    Blocked schedules  {report.blocked}")
        for title, headers, rows in _tables(report):
            print(f"\n{title} ({len(rows)})")
            if rows:
                print("  |  ".join(headers))
                for row in rows:
                    print("  |  ".join(_name(s) for s in row))
        print()
        print(*_notes(report), sep="\n")
    return 3 if args.check and report.needs_attention else 0


def configure_status(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000",
        help="Studio origin, excluding /studio. For authentication set RUNEFLEET_TOKEN.",
    )
    parser.add_argument("--timeout", type=float, default=10.0, help="Request timeout in seconds")
    parser.add_argument("--json", action="store_true", help="Print a machine-readable snapshot")
    parser.add_argument(
        "--html", type=Path, metavar="FILE", help="Write a printable offline report"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit 3 for unresolved incidents, blocked schedules or incomplete endpoint coverage",
    )
    parser.set_defaults(func=main)

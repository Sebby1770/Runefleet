"""Read and export a rehearsal without re-executing any requests."""

from __future__ import annotations

import argparse
import json
import os
from html import escape
from pathlib import Path
from typing import Any

from .client import FleetClient, Rehearsal, RehearsalObservation, RehearsalStats
from .status import _name, _utc


def _summary(job: Rehearsal) -> dict[str, Any]:
    """Omit request text, expected values, agent outputs and individual run IDs."""

    def observation(side: RehearsalObservation) -> dict[str, Any]:
        return side.model_dump(
            include={"status", "workflow_version", "revision", "verdict", "duration_ms", "cost_usd"}
        )

    return {
        **job.model_dump(
            include={
                "id",
                "name",
                "endpoint",
                "revision",
                "policy_version",
                "candidate_version",
                "created",
                "status",
                "stale",
                "finished",
                "total",
                "verdict",
                "regressions",
                "improvements",
                "unchanged_breaches",
                "changed_outputs",
                "baseline",
                "candidate",
            }
        ),
        "passes_check": job.passes_check,
        "pairs": [
            {
                "request": i,
                "baseline": observation(pair.baseline),
                "candidate": observation(pair.candidate),
                "change": pair.change,
                "output_changed": pair.output_changed,
            }
            for i, pair in enumerate(job.pairs, 1)
        ],
    }


def _percent(stats: RehearsalStats) -> str:
    return "—" if stats.pass_pct is None else f"{stats.pass_pct:g}%"


def _decision(job: Rehearsal) -> str:
    if job.stale:
        return "Recheck required"
    return {"pass": "Candidate passed", "pending": "In progress", "hold": "Hold candidate"}[
        job.verdict
    ]


def _advice(job: Rehearsal) -> str:
    if job.stale:
        return "The endpoint revision or monitoring checks changed. Rehearse against their current versions."
    if not job.done:
        return "Wait for all candidate runs to finish before reviewing the outcome."
    if job.passes_check:
        return "Every candidate request passed the pinned checks. Review changed outputs before promotion."
    if job.status in ("cancelled", "expired"):
        return "Evidence is incomplete. Repeat the rehearsal with available requests."
    return "Inspect the affected requests and revise the workflow or its checks before promotion."


def _col(label: str, stats: RehearsalStats) -> str:
    latency = "—" if stats.p95_ms is None else f"{stats.p95_ms:,.1f} ms"
    cost = "—" if stats.cost_usd is None else f"${stats.cost_usd:,.6f}".rstrip("0").rstrip(".")
    rate = _percent(stats)
    return f"""<div class="col"><h2>{label}</h2>
<strong>{rate}</strong> <span>{stats.passed}/{stats.passed + stats.breached} passed</span>
<div class="bar"><div style="width:{stats.pass_pct or 0}%"></div></div>
<span>P95 {latency} &nbsp; · &nbsp; Cost {cost}</span></div>"""


def render_brief(job: Rehearsal) -> str:
    """Render a self-contained, text-minimized decision record for the selected sample."""
    rows = []
    for i, pair in enumerate(job.pairs, 1):
        before, after = pair.baseline, pair.candidate
        version = f"v{before.workflow_version}" if before.workflow_version else "—"
        delta = {True: "Changed", False: "Same", None: "—"}[pair.output_changed]
        rows.append(
            f'<tr><th scope="row">{i:02}</th><td>{version} · {before.verdict}</td>'
            f'<td>{after.verdict}</td><td class="{pair.change}">{pair.change}</td>'
            f"<td>{delta}</td></tr>"
        )
    title = escape(_name(job.name))
    endpoint = escape(_name(job.endpoint))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title} · Runefleet</title><style>
*{{box-sizing:border-box}} body{{margin:0;background:#f5f6fc;color:#1d2041;font:15px/1.5 system-ui}}
main{{max-width:900px;margin:auto;background:white;padding:clamp(16px,5vw,45px);overflow-wrap:anywhere}}
small{{color:#5345c7;font-weight:700;letter-spacing:.09em;text-transform:uppercase}}
h1{{font-size:2.3em;letter-spacing:-.045em;line-height:1.1;margin:.4em 0}}
h2,p{{margin:0}}h2{{font-size:1.06em}}header p,span,footer{{color:#575d76}}
section{{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin:24px 0 16px}}
.col{{padding:18px;border:1px solid #dbdfee;border-radius:14px}}
strong{{display:inline-block;font-size:2.1em;letter-spacing:-.03em;margin-right:.25em}}
.bar{{height:7px;border-radius:5px;background:#eceefa;overflow:hidden;margin:5px 0 10px}}
.bar div{{height:100%;background:#7061d7}}.col+.col .bar div{{background:#118574}}
aside{{border-left:4px solid #7260d4;padding:11px 16px;background:#f5f4ff}}
aside p{{font-size:.93em}}table{{width:100%;border-collapse:collapse;margin:20px 0;text-align:left}}
td,th{{border-bottom:1px solid #e1e4ee;padding:8px 4px}}td{{text-transform:capitalize}}
.improvement{{color:#0b7662;font-weight:700}}.regression{{color:#a02a45;font-weight:700}}
footer{{font-size:.83em}}@media(max-width:600px){{section{{grid-template-columns:1fr}}
table{{font-size:12px;table-layout:fixed}}th:first-child{{width:9%}}}}
@media print{{body{{font-size:10pt}}main{{padding:0}}.col,aside,tr{{break-inside:avoid}}
.bar div{{print-color-adjust:exact}}}}</style></head><body><main>
<header><small>Runefleet &nbsp; / &nbsp; Rehearsal · {_utc(job.created)}</small>
<h1>{title}</h1><p>{endpoint} · Revision {job.revision} · Policy v{job.policy_version}
 · {job.finished}/{job.total} finished</p></header>
<section>{_col("Recorded requests", job.baseline)}{_col(f"Candidate v{job.candidate_version}", job.candidate)}</section>
<aside><h2>{_decision(job)}</h2><p>{_advice(job)}</p></aside>
<table><thead><tr><th>#</th><th>Recorded</th><th>Candidate</th><th>Outcome</th><th>Output</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table>
<footer>{job.regressions} regressions · {job.improvements} improvements · {job.changed_outputs} changed outputs
<p>Verdicts use the same policy on both sides. Pass rates include assessed requests only.
Recorded requests can span versions. This sample leaves the live endpoint unchanged.</p>
<p>Rehearsal {escape(job.id)}</p></footer></main></body></html>"""


def main(args: argparse.Namespace) -> int:
    client = FleetClient(args.url, token=os.getenv("RUNEFLEET_TOKEN") or None)
    job = (
        client.rehearsal(args.id)
        if args.wait is None
        else client.wait_rehearsal(args.id, timeout=args.wait)
    )
    if args.html:
        args.html.write_text(render_brief(job), encoding="utf-8")
    if args.json:
        print(json.dumps(_summary(job), allow_nan=False))
    else:
        print(f"{_name(job.name)} · {_decision(job)} · {job.finished}/{job.total} finished")
        print(
            f"Recorded {_percent(job.baseline)} → candidate v{job.candidate_version} {_percent(job.candidate)}"
        )
        print(
            f"{job.regressions} regressions · {job.improvements} improvements · {job.changed_outputs} changed outputs"
        )
        print(_advice(job))
    return 3 if args.check and not job.passes_check else 0


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("id", help="Rehearsal ID from its Studio link")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="Studio origin")
    parser.add_argument("--wait", type=float, metavar="SECONDS", help="Wait for a terminal result")
    parser.add_argument("--html", type=Path, metavar="FILE", help="Write a printable offline brief")
    parser.add_argument(
        "--json", action="store_true", help="Print summary JSON without request or output text"
    )
    parser.add_argument(
        "--check", action="store_true", help="Exit 3 unless the rehearsal passed and is current"
    )
    parser.set_defaults(func=main)

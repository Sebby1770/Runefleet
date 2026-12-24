"""Read an experiment without sending work or exposing trial inputs in exported briefs."""

from __future__ import annotations

import argparse
import json
import os
from html import escape
from pathlib import Path
from typing import Any

from .client import Experiment, ExperimentMetrics, ExperimentTrial, FleetClient
from .status import _name, _utc


def _safe(value: str) -> str:
    return escape(_name(value))


def _outcome(trial: ExperimentTrial) -> str:
    if trial.passed is None:
        return trial.status
    return "pass" if trial.passed else "fail"


def _summary(job: Experiment) -> dict[str, Any]:
    """Allowlist automation fields. Keep check values and trial context out of CI logs."""
    return {
        "id": job.id,
        "name": job.name,
        "status": job.status,
        "verdict": job.verdict,
        "finished": job.finished,
        "total": job.total,
        "suite_id": job.suite_id,
        "suite_version": job.suite_version,
        "baseline_id": job.baseline_id,
        "candidate_id": job.candidate_id,
        "max_latency_ms": job.max_latency_ms,
        "max_cost_usd": job.max_cost_usd,
        "baseline": job.baseline.model_dump(),
        "candidate": job.candidate.model_dump(),
        "regressions": job.regressions,
        "improvements": job.improvements,
        "flaky": job.flaky,
        "cases": [
            {
                "name": case.name,
                "change": case.change,
                "baseline": [_outcome(t) for t in case.baseline],
                "candidate": [_outcome(t) for t in case.candidate],
            }
            for case in job.cases
        ],
    }


def _money(usd: float | None) -> str:
    if usd is None:
        return "Unreported"
    return "$" + format(usd, ".6g")


def _column(metrics: ExperimentMetrics, side: str, version: int) -> str:
    rate = "—" if metrics.pass_pct is None else f"{metrics.pass_pct:g}%"
    ms = "—" if metrics.p95_ms is None else f"{metrics.p95_ms:,.1f} ms"
    return f"""<article><h2>{side} · v{version}</h2>
<strong>{rate}</strong><span> {metrics.passed} of {metrics.evaluated} passed</span>
<meter min="0" max="100" value="{metrics.pass_pct or 0}" aria-label="{side} pass rate"></meter>
<dl><dt>Test checks</dt><dd>{metrics.checks_passed} / {metrics.checks_total}</dd>
<dt>P95 duration</dt><dd>{ms}</dd>
<dt>Tokens</dt><dd>{metrics.tokens:,}</dd>
<dt>Reported cost</dt><dd>{_money(metrics.cost_usd)}</dd></dl></article>"""


def _trials(trials: list[ExperimentTrial]) -> str:
    return "".join(f'<span class="{_outcome(t)}">{_outcome(t)}</span>' for t in trials)


_STYLE = """
*{box-sizing:border-box}body{background:#f6f7fc;color:#201e36;font:15px/1.5 system-ui;margin:0}
main{max-width:950px;padding:3vw;margin:auto}
header{background:linear-gradient(115deg,#191832,#38326f);color:white;padding:26px;border-radius:18px}
h1,h2,p,dl{margin:0}h1{font-size:clamp(24px,4vw,37px);letter-spacing:-.04em}
h2{font-size:17px;letter-spacing:-.02em}header p{color:#dddbff}
small{font-size:12px;text-transform:uppercase;letter-spacing:.08em;font-weight:700}
section{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin:16px 0}
article,aside{background:white;border:1px solid #dedfeb;border-radius:14px;padding:20px;min-width:0}
strong{font-size:32px;letter-spacing:-.04em}meter{display:block;width:100%;margin:5px 0 12px}
meter::-webkit-meter-optimum-value{background:#7767de}article+article meter::-webkit-meter-optimum-value{background:#15896d}
dl{display:grid;grid-template-columns:1fr auto;font-size:14px;gap:6px}dd{font-weight:650;text-align:right;margin:0}
header,article,aside,footer{overflow-wrap:anywhere}footer{color:#504e69;font-size:13px;margin:18px 0}
.row{display:grid;grid-template-columns:1.6fr 1fr 1fr 1fr;gap:6px;align-items:center;padding:12px 0;border-bottom:1px solid #e6e5ef;break-inside:avoid}
.row span{display:inline-block;border-radius:6px;color:#53479c;background:#f1effa;padding:2px 6px;margin:2px;font-weight:600;font-size:12px}
.row .pass{color:#116153;background:#def7ed}.row .fail{color:#a03028;background:#ffebe6}
@media(max-width:620px){section{grid-template-columns:1fr}aside{padding:13px}.row{font-size:13px;grid-template-columns:1fr 1fr}.row:first-of-type{display:none}.row div:before{content:attr(data-label);display:block;font-size:12px}}
@media print{body,header{background:white;color:#1d1d37}header p{color:#474362}main,header{padding:0}}
"""


def render_brief(job: Experiment) -> str:
    """Static, printable results with no scripts, external resources or raw trial content."""
    rows = "".join(
        f'<div class="row"><b>{_safe(case.name)}</b>'
        f'<div data-label="Baseline">{_trials(case.baseline)}</div>'
        f'<div data-label="Candidate">{_trials(case.candidate)}</div>'
        f'<div data-label="Change">{_safe(case.change.capitalize())}</div></div>'
        for case in job.cases
    )
    limits = []
    if job.max_latency_ms is not None:
        limits.append(f"{job.max_latency_ms:,} ms")
    if job.max_cost_usd is not None:
        limits.append(_money(job.max_cost_usd))
    decision = {
        "pass": "Candidate passed",
        "hold": "Hold candidate",
        "pending": "Evaluation in progress",
    }[job.verdict]
    reason = " ".join(_safe(r) for r in job.reasons)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Runefleet · {_safe(job.name)}</title><style>{_STYLE}</style></head>
<body><main><header><small>Runefleet &nbsp; / &nbsp; Experiment · {_utc(job.created)}</small>
<h1>{_safe(job.name)}</h1><p>{_safe(job.workflow_name)} · {_safe(job.suite_name)} v{job.suite_version}
 · {job.finished} of {job.total} trials finished</p></header>
<section>{_column(job.baseline, "Baseline", job.baseline_version)}{_column(job.candidate, "Candidate", job.candidate_version)}</section>
<aside><h2>{decision}</h2><p>{reason}</p>
<div class="row"><b>Test case</b><b>Baseline</b><b>Candidate</b><b>Change</b></div>
{rows}</aside><footer><p>Candidate limits per trial · {" and ".join(limits) or "No additional limits"}</p>
<p>Every candidate trial must pass. Percentages cover evaluated trials. P95 uses completed trials.
The verdict applies to this sample and does not change any deployment.</p></footer></main></body></html>"""


def main(args: argparse.Namespace) -> int:
    client = FleetClient(args.url, token=os.getenv("RUNEFLEET_TOKEN") or None)
    job = (
        client.experiment(args.id)
        if args.wait is None
        else client.wait_experiment(args.id, timeout=args.wait)
    )
    if args.html:
        args.html.write_text(render_brief(job), encoding="utf-8")
    if args.json:
        print(json.dumps(_summary(job), allow_nan=False))
    else:
        print(f"{_name(job.name)} · {job.verdict.upper()} · {job.finished}/{job.total} finished")
        for title, version, side in [
            ("Baseline", job.baseline_version, job.baseline),
            ("Candidate", job.candidate_version, job.candidate),
        ]:
            print(
                f"{title} v{version}    {side.passed}/{side.evaluated} passed    {_money(side.cost_usd)}"
            )
        for case in job.cases:
            print(f"{case.change:12} {_name(case.name)}")
        for reason in job.reasons:
            print(_name(reason))
    return 3 if args.check and job.verdict != "pass" else 0


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("id", help="Experiment ID from its Studio link")
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000",
        help="Studio origin. Set RUNEFLEET_TOKEN to authenticate.",
    )
    parser.add_argument(
        "--wait", type=float, metavar="SECONDS", help="Wait for completion up to this deadline"
    )
    parser.add_argument(
        "--html", type=Path, metavar="FILE", help="Write a printable offline experiment brief"
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print summary JSON without prompts, raw outputs or test values",
    )
    parser.add_argument("--check", action="store_true", help="Exit 3 unless the verdict is pass")
    parser.set_defaults(func=main)

"""Operator reports must be usable in CI and safe to open as static files."""

import json

import pytest

from runefleet.cli import main
from runefleet.client import FleetClient, FleetError
from runefleet.status import render_html, summarize


def report(*, incident=None, state="scheduled", partial=False):
    item = {
        "name": "notes",
        "revision": 2,
        "paused": False,
        "health": "degraded" if incident else "healthy",
        "passed": 88,
        "breached": 12,
        "total": 100,
        "p95_ms": 4.3,
        "partial": True,
        "policy": {"required_text": "secret-rule"},
        "incident": {"status": incident, "count": 2, "token": "secret-token"} if incident else None,
    }
    plan = {
        "name": "East <script>alert(1)</script> & west\x1b[31m",
        "endpoint": "notes",
        "revision": 2,
        "status": state,
        "next_at": 3700,
        "dispatched": 1,
        "max_runs": 5,
        "prompt": "secret-prompt",
    }
    return summarize(
        {"as_of": 100.0, "partial": partial, "endpoints": [item]},
        {
            "enabled": True,
            "schedules": [plan, dict(plan, status="completed"), dict(plan, status="stopped")],
        },
    )


@pytest.mark.parametrize(
    ("values", "code"),
    [
        ({}, 0),
        ({"state": "paused"}, 0),
        ({"state": "blocked"}, 3),
        ({"incident": "open"}, 3),
        ({"incident": "acknowledged"}, 3),
        ({"partial": True}, 3),
    ],
)
def test_check_and_export(values, code, monkeypatch, tmp_path, capsys):
    snapshot = report(**values)
    monkeypatch.setenv("RUNEFLEET_TOKEN", "secret-bearer")

    def read(client):
        assert client._token == "secret-bearer"
        return snapshot

    monkeypatch.setattr(FleetClient, "status", read)
    path = tmp_path / "workspace.html"
    assert main(["status", "--check", "--json", "--html", str(path)]) == code
    stdout = capsys.readouterr().out
    assert json.loads(stdout) == snapshot.model_dump()
    assert len(snapshot.schedules) == 1
    html = path.read_text(encoding="utf-8")
    assert "default-src 'none'" in html and "&lt;script&gt;" in html
    assert "<script" not in html and "secret-" not in html + stdout
    assert ("1970-01-01 01:01 UTC" in html) == (snapshot.schedules[0].status == "scheduled")
    assert main(["status"]) == 0
    text = capsys.readouterr().out
    assert "notes" in text and "secret-" not in text and "\x1b" not in text


def test_empty_snapshot_and_unavailable_server(monkeypatch, tmp_path, capsys):
    empty = summarize(
        {"as_of": 100, "partial": False, "endpoints": []}, {"enabled": False, "schedules": []}
    )
    assert "No unresolved alerts" in render_html(empty)
    assert "Unattended dispatch is disabled" in render_html(empty)
    path = tmp_path / "workspace.html"

    def fail(_):
        raise FleetError("Studio returned HTTP 403.", status=403)

    monkeypatch.setattr(FleetClient, "status", fail)
    assert main(["status", "--json", "--check", "--html", str(path)]) == 1
    captured = capsys.readouterr()
    assert "403" in captured.err and captured.out == "" and not path.exists()

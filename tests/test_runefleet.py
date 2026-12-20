"""Runefleet and pre-rename clients share one runtime, wire format and on-disk state."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

import aetheragents
import runefleet
from aetheragents.blueprints import build_blueprint as legacy_build
from aetheragents.cli import main as legacy_cli
from runefleet.agent_profiles import AgentProfile
from runefleet.blueprints import build_blueprint
from runefleet.cli import main
from runefleet.workflow_tests import Case, Check, Suite, grade

DEFINITION = {
    "name": "Release notes",
    "nodes": [{"id": "notes", "name": "Notes", "operation": "clean"}],
}


def test_public_types_and_exceptions_match():
    for name in aetheragents.__all__:
        assert name in runefleet.__all__
        assert getattr(runefleet, name) is getattr(aetheragents, name)
    assert runefleet.RunefleetError is aetheragents.AetherError
    with pytest.raises(runefleet.RunefleetError):
        raise aetheragents.ProviderError("test")
    profile = AgentProfile(
        id="editor",
        name="Editor",
        revision="v1",
        factory=lambda: aetheragents.Agent("Editor", aetheragents.MockProvider(["done"])),
    )
    assert isinstance(profile.factory(), runefleet.Agent)


def test_session_checkpoint_and_cli_round_trip(tmp_path, capsys):
    session = tmp_path / "session.json"
    assert legacy_cli(["run", "first", "--session", str(session)]) == 0
    assert runefleet.Session(path=session).replay_prompt() == "first"
    assert main(["run", "second", "--session", str(session)]) == 0
    assert aetheragents.Session(path=session).replay_prompt() == "second"

    checkpoint = tmp_path / "workflow.json"
    prompt = "  ship    today  "
    previous = legacy_build(DEFINITION).run(prompt, checkpoint=checkpoint)
    resumed = build_blueprint(DEFINITION).run(prompt, checkpoint=checkpoint, resume=True)
    assert resumed.outputs == previous.outputs == {"notes": "ship today"}

    workflow_file, suite_file = tmp_path / "workflow-export.json", tmp_path / "tests.json"
    workflow_file.write_text(json.dumps(DEFINITION), encoding="utf-8")
    suite = Suite(
        name="Spacing",
        cases=[
            Case(
                name="Clean notes",
                prompt=prompt,
                checks=[Check(node="notes", kind="equals", value="ship today")],
            )
        ],
    )
    capsys.readouterr()
    command = ["workflow-tests", str(workflow_file), str(suite_file)]
    suite_file.write_text(suite.model_dump_json(), encoding="utf-8")
    assert main(command) == 0
    assert json.loads(capsys.readouterr().out) == grade(suite, [resumed])
    suite.cases[0].checks[0].value = "ship tomorrow"
    suite_file.write_text(suite.model_dump_json(), encoding="utf-8")
    assert main(command) == 1
    assert json.loads(capsys.readouterr().out)["failed"] == 1


def test_cli_name_and_release_gate(capsys):
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == f"runefleet {runefleet.__version__}"
    assert main(["release-eval", "--gate"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["passed"] == report["total"] > 0


@pytest.mark.parametrize(
    ("module", "flag"),
    [
        ("runefleet", "workflow-tests"),
        ("runefleet.studio", "--agent-file"),
        ("runefleet.release_eval", "--gate"),
        ("runefleet.workflow_tests", "suite"),
    ],
)
def test_module_entry_points(module, flag):
    help_text = subprocess.check_output([sys.executable, "-m", module, "--help"], text=True)
    assert flag in help_text


def test_studio_keeps_the_previous_database_location(monkeypatch, tmp_path, capsys):
    pytest.importorskip("fastapi")
    uvicorn = pytest.importorskip("uvicorn")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    servers = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: servers.append((app, options)))
    assert main(["studio", "--port", "8123"]) == 0
    app, options = servers[0]
    assert app.title == "Runefleet"
    assert options == {"host": "127.0.0.1", "port": 8123}
    assert (tmp_path / ".local/share/aetheragents/studio.sqlite3").is_file()
    assert "Runefleet Studio" in capsys.readouterr().out
    with pytest.raises(SystemExit) as error:
        main(["studio", "--host", "0.0.0.0"])
    assert error.value.code == 2
    assert "Use --identities" in capsys.readouterr().err
    assert len(servers) == 1

"""Portable package tests for the core-only command and authenticated Studio."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from runefleet.cli import main
from runefleet.packages import (
    MAX_BYTES,
    PackageError,
    PackageImport,
    PackagePreview,
    WorkflowPackage,
)

API = "/studio/api"
ROOT = API + "/packages"
OP = {"Authorization": "Bearer editor"}
VIEW = {"Authorization": "Bearer read"}
WEST = {"Authorization": "Bearer west"}


def package():
    return WorkflowPackage.create(
        {
            "name": "Planning review",
            "prompt": "Meeting notes go here.",
            "nodes": [
                {"id": "notes", "name": "Notes", "operation": "clean"},
                {
                    "id": "actions",
                    "name": "Actions",
                    "operation": "checklist",
                    "depends_on": ["notes"],
                },
            ],
        },
        {
            "name": "Action checks",
            "cases": [
                {
                    "name": "One action",
                    "prompt": "Review   the pilot.",
                    "checks": [
                        {"node": "actions", "kind": "equals", "value": "- [ ] Review the pilot."}
                    ],
                }
            ],
        },
    )


def with_profile():
    definition = package().definition.model_dump()
    definition["nodes"][1].update(
        operation="agent", profile_id="action-items", profile_revision="v1"
    )
    return WorkflowPackage.create(definition, package().suite)


def test_core_roundtrip_and_cli_gate(tmp_path, capsys):
    portable = package()
    # Some editors save a UTF-8 byte-order mark. Accept it just like browser previews.
    assert WorkflowPackage.from_json(b"\xef\xbb\xbf" + portable.to_json().encode()) == portable
    file = tmp_path / "flow.runefleet.json"
    file.write_text(portable.to_json(), encoding="utf-8")
    assert WorkflowPackage.load(file) == portable
    assert main(["package", "validate", str(file), "--json"]) == 0
    verdict = json.loads(capsys.readouterr().out)
    assert verdict["valid"] and verdict["can_test_offline"] and verdict["cases"] == 1
    assert main(["package", "test", str(file), "--json"]) == 0
    output = capsys.readouterr().out
    assert "pilot" not in output and json.loads(output)["passed"] == 1
    assert main(["package", "test", str(file)]) == 0
    assert "PASS" in capsys.readouterr().out
    failed = tmp_path / "changed.json"
    failed.write_text(portable.to_json().replace("checklist", "clean"), encoding="utf-8")
    assert main(["package", "test", str(failed), "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["cases"][0]["failures"][0]["node"] == "actions"
    assert result["failed"] == 1 and "pilot" not in json.dumps(result)
    assert main(["package", "diff", str(file), str(failed), "--check", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["changes"] == [
        {"area": "agent", "item": "actions", "action": "changed", "fields": ["operation"]}
    ]
    assert main(["package", "diff", str(file), str(file), "--check"]) == 0
    assert "No changes" in capsys.readouterr().out


def test_offline_rejects_profile_and_missing_suite_before_execution(monkeypatch, tmp_path, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("A profile or a missing suite must prevent all execution")

    monkeypatch.setattr("runefleet.packages.build_blueprint", unexpected)
    file = tmp_path / "plan.json"
    for value in (with_profile(), WorkflowPackage.create(package().definition)):
        file.write_text(value.to_json(), encoding="utf-8")
        assert main(["package", "validate", str(file), "--json"]) == 0
        assert not json.loads(capsys.readouterr().out)["can_test_offline"]
        assert main(["package", "test", str(file), "--json"]) == 2
        assert "error" in json.loads(capsys.readouterr().out)
        with pytest.raises(PackageError):
            value.run_tests()
    assert main(["package", "test", str(tmp_path / "missing")]) == 2
    assert "Unable to read" in capsys.readouterr().err


def test_strict_json_and_limits(tmp_path, capsys):
    text = package().to_json()
    for invalid in (
        b"\xff",
        "[]",
        "[" * 2000,
        text.replace("runefleet.workflow/v1", "runefleet.workflow/v2"),
        text.replace("transforms-v1", "transforms-v2"),
        text.replace('"format":', '"format":"ignored","format":'),
        text.replace('"operation":', '"operation":"ignored","operation":'),
        text.replace('"notes"]', '"actions"]'),
        text.replace('"node":"actions"', '"node":"missing"'),
        text.replace('"node":', '"private-text":'),
        text.replace("checklist", "private-text"),
        text.replace("Meeting notes", "api_key=private-text"),
        text.replace("- [ ] Review", "Bearer private-text"),
        text.replace("Planning review", "\\ud800"),
        "é" * (MAX_BYTES // 2 + 1),
    ):
        with pytest.raises(PackageError) as exc:
            WorkflowPackage.from_json(invalid)
        assert "private-text" not in str(exc.value)
    oversized = tmp_path / "huge.json"
    oversized.write_bytes(text.encode() + b" " * MAX_BYTES)
    assert main(["package", "validate", str(oversized), "--json"]) == 2
    assert "4 MiB" in json.loads(capsys.readouterr().out)["error"]


def test_diff_detects_dependency_order_and_suite_changes():
    p = package()
    original = p.model_dump()
    original["definition"]["nodes"].insert(
        1, {"id": "size", "name": "Statistics", "operation": "stats"}
    )
    original["definition"]["nodes"][-1]["depends_on"] = ["notes", "size"]
    before = WorkflowPackage.model_validate(original)
    original["definition"]["nodes"][-1]["depends_on"].reverse()
    original["definition"]["prompt"] = "Private sample"
    original["suite"]["cases"][0]["checks"][0]["value"] = "Private expectation"
    after = WorkflowPackage.model_validate(original)
    diff = before.compare(after)
    assert [(c.area, c.fields) for c in diff.changes] == [
        ("workflow", ["prompt"]),
        ("agent", ["depends_on"]),
        ("case", ["checks"]),
    ]
    assert "Private" not in diff.model_dump_json()
    empty = WorkflowPackage.create(p.definition)
    assert [c.action for c in empty.compare(before).changes if c.area in {"case", "suite"}] == [
        "added",
        "added",
    ]
    assert [c.action for c in before.compare(empty).changes if c.area in {"case", "suite"}] == [
        "removed",
        "removed",
    ]


@pytest.fixture
def settings(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from aetheragents.workspace import Identity, StudioSettings

    return StudioSettings(
        database=tmp_path / "packages.db",
        workflow_workspace="east",
        identities={
            "editor": Identity(user="Dana", workspace="east", role="operator"),
            "read": Identity(user="Ivy", workspace="east", role="viewer"),
            "west": Identity(user="Dana", workspace="west", role="admin"),
        },
        redactions=("private-text",),
    )


def connect(settings):
    from fastapi.testclient import TestClient

    from aetheragents.studio import create_studio_app

    agents = Path(__file__).resolve().parents[1] / "examples" / "studio_agents.py"
    return TestClient(create_studio_app(settings=settings, agent_file=agents))


@pytest.fixture
def client(settings):
    with connect(settings) as http:
        yield http


def post(client, action, data, status=200, headers=OP):
    response = client.post(ROOT + "/" + action, json=data, headers=headers)
    assert response.status_code == status, response.text
    if response.is_success:
        assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_preview_export_and_atomic_copy(client, settings):
    content = package().to_json()
    body = {"content": content}
    preview = post(client, "preview", body, headers=VIEW)
    assert PackagePreview.model_validate(preview).package == package()
    assert preview["summary"] == {
        "name": "Planning review",
        "nodes": 2,
        "edges": 1,
        "outputs": ["actions"],
        "cases": 1,
        "checks": 1,
        "bytes": len(content.encode()),
        "profiles": [],
        "can_import": True,
    }
    post(client, "import", {**body, "request_key": "denied"}, 403, VIEW)
    post(client, "preview", body, 401, {})
    with settings.connect() as db:
        assert db.execute("SELECT count(*) FROM studio_blueprints").fetchone()[0] == 0
    source = post(client, "import", {**body, "request_key": "save"}, 201)
    saved = PackageImport.model_validate(source)
    assert saved.workflow.version == 1 and saved.suite.version == 1
    assert saved.workflow.blueprint_id == saved.suite.blueprint_id
    query = {"workflow_id": saved.workflow.id, "suite_id": saved.suite.id, "suite_version": 1}
    response = client.get(ROOT + "/export", params=query, headers=VIEW)
    assert response.status_code == 200 and response.json() == preview
    export = response.json()["package"]
    assert "blueprint_id" not in str(export) and "Dana" not in str(export)
    assert client.get(ROOT + "/export", params=query, headers=WEST).status_code == 404
    assert (
        client.get(
            ROOT + "/export",
            params={"workflow_id": saved.workflow.id, "suite_id": saved.suite.id},
            headers=VIEW,
        ).status_code
        == 422
    )

    duplicate = post(
        client,
        "import",
        {"content": json.dumps(export), "request_key": "copy", "name": "Planning copy"},
        201,
    )
    assert duplicate["workflow"]["name"] == "Planning copy"
    assert duplicate["workflow"]["id"] != saved.workflow.id
    assert duplicate["suite"]["id"] != saved.suite.id
    mismatch = {**query, "suite_id": duplicate["suite"]["id"]}
    assert client.get(ROOT + "/export", params=mismatch, headers=VIEW).status_code == 409
    plain = client.get(
        ROOT + "/export", params={"workflow_id": saved.workflow.id}, headers=VIEW
    ).json()
    assert plain["package"]["suite"] is None and plain["summary"]["checks"] == 0
    assert (
        post(
            client,
            "import",
            {"content": json.dumps(plain["package"]), "request_key": "without"},
            201,
        )["suite"]
        is None
    )
    delta = post(
        client, "diff", {"before": content, "after": json.dumps(plain["package"])}, headers=VIEW
    )
    assert delta["changed"] and [c["area"] for c in delta["changes"]] == ["suite", "case"]
    assert "pilot" not in str(delta)
    with settings.connect() as db:
        assert db.execute("SELECT count(*) FROM workflow_runs").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT count(*) FROM studio_audit WHERE action='package.imported'"
            ).fetchone()[0]
            == 3
        )


def test_idempotency_under_race_after_edits_and_restart(client, settings):
    data = {"content": package().to_json(), "request_key": "retry"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: post(client, "import", data, 201), range(4)))
    original = results[0]
    assert all(r == original for r in results)
    post(client, "import", {**data, "name": "New title"}, 409)
    changed = data["content"].replace("checklist", "clean")
    post(client, "import", {**data, "content": changed}, 409)
    assert post(client, "import", data, 201, WEST)["workflow"]["id"] != original["workflow"]["id"]
    with settings.connect() as db:
        for table in ("studio_blueprints", "studio_test_suites", "studio_package_imports"):
            assert (
                db.execute(f"SELECT count(*) FROM {table} WHERE workspace='east'").fetchone()[0]
                == 1
            )
    base = {"blueprint_id": original["workflow"]["blueprint_id"], "base_version": 1}
    revision = client.post(
        API + "/blueprints",
        headers=OP,
        json={**base, "definition": json.loads(changed)["definition"], "request_key": "update"},
    )
    assert revision.status_code == 201
    suite = client.post(
        API + "/test-suites",
        headers=OP,
        json={
            **base,
            "suite_id": original["suite"]["id"],
            "name": "Edited suite",
            "cases": original["suite"]["cases"],
        },
    )
    assert suite.status_code == 201
    with connect(settings) as restarted:
        assert post(restarted, "import", data, 201) == original


def test_import_write_failure_rolls_back_both_definitions_and_audit(client, settings):
    data = {"content": package().to_json(), "request_key": "intent"}
    with settings.connect() as db:
        db.execute("""CREATE TRIGGER break_import BEFORE INSERT ON studio_package_imports
                      BEGIN SELECT RAISE(ABORT,'test rollback'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="test rollback"):
        client.post(ROOT + "/import", headers=OP, json=data)
    with settings.connect() as db:
        for table in (
            "studio_blueprints",
            "studio_test_suites",
            "studio_package_imports",
            "studio_audit",
        ):
            assert (
                db.execute(f"SELECT count(*) FROM {table} WHERE workspace='east'").fetchone()[0]
                == 0
            )
        db.execute("DROP TRIGGER break_import")
    assert post(client, "import", data, 201)["suite"]["version"] == 1


def test_profile_pins_checked_without_calling_agent(client, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Import and preview must not create an agent")

    monkeypatch.setattr("aetheragents.agent_profiles.ProfileCatalog.build", unexpected)
    content = with_profile().to_json()
    preview = post(client, "preview", {"content": content}, headers=VIEW)
    assert preview["summary"]["profiles"] == [
        {"id": "action-items", "revision": "v1", "available": True}
    ]
    assert preview["summary"]["can_import"]
    post(client, "import", {"content": content, "request_key": "available"}, 201)
    for changed, headers in [
        (content, WEST),
        (content.replace('profile_revision":"v1', 'profile_revision":"v2'), OP),
    ]:
        preview = post(client, "preview", {"content": changed}, headers=headers)
        assert not preview["summary"]["can_import"]
        assert not preview["summary"]["profiles"][0]["available"]
        post(client, "import", {"content": changed, "request_key": "missing"}, 409, headers)


def test_secrets_never_reflected_or_exported(client, settings):
    content = package().to_json()
    for bad in (
        content.replace("Meeting", "private-text"),
        content.replace("pilot", "private-text"),
        content.replace("clean", "private-text"),
        content.replace("review", "api_key=private-text"),
    ):
        for action, data in [
            ("preview", {"content": bad}),
            ("import", {"content": bad, "request_key": "invalid"}),
            ("diff", {"before": bad, "after": content}),
        ]:
            assert "private-text" not in str(post(client, action, data, 422))
    post(client, "preview", {"content": content, "name": "private-text"}, 422)
    saved = post(client, "import", {"content": content, "request_key": "valid"}, 201)
    settings.redactions = ("Meeting notes",)
    response = client.get(
        ROOT + "/export", params={"workflow_id": saved["workflow"]["id"]}, headers=VIEW
    )
    assert response.status_code == 422 and "Meeting notes" not in response.text


def test_bundled_examples_pass_all_offline_checks():
    from importlib.resources import files

    directory = files("runefleet").joinpath("starters")
    results = {}
    for path in directory.iterdir():
        if path.name.endswith(".runefleet.json"):
            starter = WorkflowPackage.from_json(path.read_bytes())
            assert starter.definition.prompt and not starter.profiles
            score = starter.run_tests()
            assert score["total"] == score["passed"] == 3
            results[starter.definition.name] = score["checks_passed"]
    assert results == {"Support handoff": 8, "Launch review": 9, "Editorial brief": 9}


def test_starter_preview_is_authorized_and_filtered_by_workspace(client, settings):
    route = ROOT + "/starters"
    assert client.get(route).status_code == 401
    response = client.get(route, headers=VIEW)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    items = response.json()["starters"]
    assert [s["slug"] for s in items] == ["support-handoff", "launch-review", "editorial-brief"]
    for item in items:
        preview = PackagePreview.model_validate(item)
        assert preview.summary.can_import and preview.summary.cases == 3
        assert preview.summary.name == preview.package.definition.name
    settings.redactions = ("launch-review", "Café")
    filtered = client.get(route, headers=VIEW).json()["starters"]
    assert filtered == items[:1]
    with settings.connect() as db:
        assert db.execute("SELECT count(*) FROM studio_blueprints").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM workflow_runs").fetchone()[0] == 0

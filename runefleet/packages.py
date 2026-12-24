"""Portable, data-only Builder definitions and Test lab suites."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from aetheragents._sensitive import SECRET
from aetheragents.blueprints import ENGINE_REVISION, AgentNode, Blueprint, build_blueprint
from aetheragents.workflow_tests import Suite, grade

FORMAT = "runefleet.workflow/v1"
MAX_BYTES = 4 * 1024 * 1024


class PackageError(ValueError):
    """Package input or operation rejected without echoing private file contents."""


def _object(pairs: list[tuple[str, Any]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise PackageError("Remove duplicate JSON keys from the package.")
    return result


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _strings(child)


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, hide_input_in_errors=True)


class PackageChange(_Record):
    area: Literal["workflow", "agent", "suite", "case"]
    item: str
    action: Literal["added", "removed", "changed"]
    fields: list[str]


class PackageDiff(_Record):
    changed: bool
    changes: list[PackageChange]


class WorkflowPackage(_Record):
    """A versioned JSON document containing one workflow and an optional suite."""

    model_config = ConfigDict(extra="forbid")
    format: Literal["runefleet.workflow/v1"]
    engine: str
    definition: Blueprint = Field(repr=False)
    suite: Suite | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def validate_contents(self) -> WorkflowPackage:
        if self.engine != ENGINE_REVISION:
            raise PackageError("Unsupported workflow engine revision.")
        if any(SECRET.search(text) for text in self.text_fields()):
            raise PackageError("Remove sensitive values from the package.")
        if self.suite:
            known = {node.id for node in self.definition.nodes}
            for index, case in enumerate(self.suite.cases, 1):
                if any(check.node not in known for check in case.checks):
                    raise PackageError(f"Case {index} checks an agent absent from the workflow.")
        return self

    def text_fields(self) -> Iterator[str]:
        """Visit all definition and suite strings for the workspace redaction policy."""
        yield from _strings(self.model_dump(include={"definition", "suite"}))

    @classmethod
    def create(
        cls, definition: Blueprint | dict, suite: Suite | dict | None = None
    ) -> WorkflowPackage:
        """Prepare a document using this SDK's format and engine revision."""
        return cls.model_validate(
            {"format": FORMAT, "engine": ENGINE_REVISION, "definition": definition, "suite": suite}
        )

    @classmethod
    def from_json(cls, content: str | bytes) -> WorkflowPackage:
        """Validate bounded UTF-8 JSON, rejecting duplicate keys at any depth."""
        try:
            if len(content) > MAX_BYTES or (
                isinstance(content, str) and len(content.encode()) > MAX_BYTES
            ):
                raise PackageError("Choose a package of at most 4 MiB.")
            text = content.decode("utf-8") if isinstance(content, bytes) else content
            data = json.loads(text.removeprefix("\ufeff"), object_pairs_hook=_object)
            if not isinstance(data, dict) or data.get("format") != FORMAT:
                raise PackageError(
                    "Expected a Runefleet workflow package in format " + FORMAT + "."
                )
            if data.get("engine") != ENGINE_REVISION:
                raise PackageError("Unsupported workflow engine revision.")
            return cls.model_validate(data)
        except PackageError:
            raise
        except ValidationError as exc:
            # Unknown keys and invalid values may be private. Report only checked errors.
            first = exc.errors(include_input=False, include_url=False)[0]
            reason = first.get("ctx", {}).get("error")
            if isinstance(reason, PackageError):
                raise PackageError(str(reason)) from None
            if first["loc"][:1] == ("definition",):
                raise PackageError(
                    "Invalid workflow. Check the agents, limits and connections."
                ) from None
            if first["loc"][:1] == ("suite",):
                raise PackageError(
                    "Invalid suite. Check the case names, prompts and assertions."
                ) from None
            raise PackageError("Unexpected fields in the workflow package.") from None
        except (ValueError, RecursionError):
            raise PackageError("Choose a valid UTF-8 JSON package.") from None

    @classmethod
    def load(cls, path: Path | str) -> WorkflowPackage:
        """Read at most one byte beyond the package limit."""
        with Path(path).open("rb") as file:
            return cls.from_json(file.read(MAX_BYTES + 1))

    def to_json(self) -> str:
        """Produce a portable JSON string without any workspace metadata."""
        return self.model_dump_json()

    @property
    def profiles(self) -> list[tuple[str, str]]:
        return sorted(
            {
                (node.profile_id, node.profile_revision)
                for node in self.definition.nodes
                if isinstance(node, AgentNode)
            }
        )

    def run_tests(self) -> dict[str, Any]:
        """Run built-in text operations only. Return counts and per-case failures."""
        suite = self.suite
        if not suite:
            raise PackageError("This package has no test suite. Export one with tests.")
        if self.profiles:
            raise PackageError("Server agents cannot run in the offline package test.")
        results = [build_blueprint(self.definition.model_dump()).run(c.prompt) for c in suite.cases]
        report = grade(suite, results)
        return {
            **{
                k: report[k] for k in ("total", "passed", "failed", "checks_passed", "checks_total")
            },
            "cases": [
                {
                    "name": case["name"],
                    "passed": case["passed"],
                    "status": case["status"],
                    "failures": [
                        {key: check[key] for key in ("node", "kind", "reason")}
                        for check in case["checks"]
                        if not check["passed"]
                    ],
                }
                for case in report["cases"]
            ],
        }

    def compare(self, after: WorkflowPackage) -> PackageDiff:
        """Report changed fields without copying prompts, output notes or expectations."""
        changes: list[PackageChange] = []

        def compare_item(
            area: Literal["workflow", "agent", "suite", "case"],
            item: str,
            old: dict | None,
            new: dict | None,
        ) -> None:
            if old == new:
                return
            action: Literal["added", "removed", "changed"] = (
                "added" if old is None else "removed" if new is None else "changed"
            )
            fields = []
            if old is not None and new is not None:
                fields = sorted(
                    key for key in old.keys() | new.keys() if old.get(key) != new.get(key)
                )
            changes.append(PackageChange(area=area, item=item, action=action, fields=fields))

        def parts(source: WorkflowPackage) -> tuple[dict, dict, dict | None, dict]:
            flow = source.definition.model_dump()
            nodes = {n["id"]: n for n in flow.pop("nodes")}
            flow["nodes"] = list(nodes)
            suite = source.suite.model_dump() if source.suite else None
            cases = {}
            if suite:
                cases = {c["name"]: c for c in suite.pop("cases")}
                suite["cases"] = list(cases)
            return flow, nodes, suite, cases

        wf1, n1, s1, c1 = parts(self)
        wf2, n2, s2, c2 = parts(after)
        compare_item("workflow", wf2["name"], wf1, wf2)
        for key in sorted(n1.keys() | n2.keys()):
            compare_item("agent", key, n1.get(key), n2.get(key))
        if s2 or s1:
            compare_item("suite", (s2 or s1 or {})["name"], s1, s2)
        for key in sorted(c1.keys() | c2.keys()):
            compare_item("case", key, c1.get(key), c2.get(key))
        return PackageDiff(changed=bool(changes), changes=changes)


class PackageProfile(_Record):
    id: str
    revision: str
    available: bool


class PackageSummary(_Record):
    name: str
    nodes: int
    edges: int
    outputs: list[str]
    cases: int
    checks: int
    bytes: int
    profiles: list[PackageProfile]
    can_import: bool


class PackagePreview(_Record):
    package: WorkflowPackage
    summary: PackageSummary


class ImportedWorkflow(_Record):
    id: str
    blueprint_id: str
    version: int
    name: str


class ImportedSuite(_Record):
    id: str
    blueprint_id: str
    version: int
    name: str


class PackageImport(_Record):
    workflow: ImportedWorkflow
    suite: ImportedSuite | None


def configure_parser(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="package_action", required=True)
    for name, help_text in (
        ("validate", "Check a workflow package without running it"),
        ("test", "Run the bundled tests with built-in operations"),
        ("diff", "List workflow and test changes between packages"),
    ):
        command = actions.add_parser(name, help=help_text)
        command.add_argument("file", type=Path, metavar="BEFORE" if name == "diff" else "FILE")
        if name == "diff":
            command.add_argument("after", type=Path, metavar="AFTER")
            command.add_argument("--check", action="store_true", help="Exit 1 when packages differ")
        command.add_argument("--json", action="store_true", help="Print machine-readable results")
        command.set_defaults(func=main)


def main(args: argparse.Namespace) -> int:
    """CLI exit codes are 0 for success, 1 for a failed check, 2 for invalid inputs."""
    try:
        package = WorkflowPackage.load(args.file)
        code = 0
        result: dict[str, Any]
        if args.package_action == "validate":
            cases = package.suite.cases if package.suite else []
            result = {
                "valid": True,
                "name": package.definition.name,
                "nodes": len(package.definition.nodes),
                "cases": len(cases),
                "checks": sum(len(c.checks) for c in cases),
                "profiles": [{"id": i, "revision": r} for i, r in package.profiles],
                "can_test_offline": bool(cases) and not package.profiles,
            }
            lines = [
                "Valid package · " + json.dumps(result["name"]),
                f"{result['nodes']} agents · {result['cases']} cases · {result['checks']} checks",
                "Offline tests available"
                if result["can_test_offline"]
                else "Offline tests unavailable",
            ]
            lines.extend(f"Requires {i} @ {r}" for i, r in package.profiles)
        elif args.package_action == "diff":
            diff = package.compare(WorkflowPackage.load(args.after))
            code = int(args.check and diff.changed)
            result = diff.model_dump()
            lines = [
                " · ".join(
                    filter(None, (c.action, c.area, json.dumps(c.item), ", ".join(c.fields)))
                )
                for c in diff.changes
            ] or ["No changes."]
        else:
            result = package.run_tests()
            code = int(result["failed"] > 0)
            lines = [f"{result['passed']} of {result['total']} cases passed"]
            for case in result["cases"]:
                lines.append(
                    ("PASS" if case["passed"] else "FAIL") + "  " + json.dumps(case["name"])
                )
                for failure in case["failures"]:
                    lines.append(f"  {failure['node']} · {failure['kind']} · {failure['reason']}")
    except (OSError, PackageError) as exc:
        message = str(exc) if isinstance(exc, PackageError) else "Unable to read package file."
        if args.json:
            print(json.dumps({"error": message}))
        else:
            print(message, file=sys.stderr)
        return 2
    print(json.dumps(result) if args.json else "\n".join(lines))
    return code

"""Workspace-scoped export, inspection and atomic import of workflow packages."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from importlib.resources import files
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from runefleet.packages import (
    MAX_BYTES,
    PackageDiff,
    PackageError,
    PackagePreview,
    PackageProfile,
    PackageSummary,
    WorkflowPackage,
)

from .blueprint_api import BlueprintStore, PublishRequest, _entry
from .runstore import digest
from .test_lab import SaveSuite, _find_suite, _publish_in, _suite
from .workspace import Identity, StudioSettings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_package_imports (
    workspace TEXT NOT NULL, author TEXT NOT NULL, request_hash TEXT NOT NULL,
    signature TEXT NOT NULL, workflow_id TEXT NOT NULL, suite_id TEXT,
    PRIMARY KEY (workspace, author, request_hash)
);
"""

# Keep the package as text until its duplicate-key and byte-limit checks run.
_Content = Annotated[str, Field(min_length=1, max_length=MAX_BYTES, repr=False)]


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    content: _Content
    name: str | None = Field(default=None, min_length=1, max_length=80)


class ImportRequest(PreviewRequest):
    request_key: str = Field(min_length=1, max_length=160, pattern=r"^\S+$", repr=False)


class DiffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    before: _Content
    after: _Content


def _public(settings: StudioSettings, package: WorkflowPackage) -> WorkflowPackage:
    # Workspace redactions can change after publication. Fail rather than corrupt
    # identifiers, references or expectations while serializing the package.
    if any(settings.redact(s) != s for s in package.text_fields()):
        raise HTTPException(422, "Remove sensitive values from the package.")
    return package


def _read(settings: StudioSettings, content: str, name: str | None = None) -> WorkflowPackage:
    try:
        package = _public(settings, WorkflowPackage.from_json(content))
    except PackageError as exc:
        raise HTTPException(422, str(exc)) from exc
    if name is not None:
        if not name.strip() or settings.redact(name) != name:
            raise HTTPException(422, "Choose a nonblank workflow name without sensitive values.")
        updated = package.definition.model_dump()
        updated["name"] = name.strip()
        package = WorkflowPackage.create(updated, package.suite)
    return package


def _preview(package: WorkflowPackage, blueprints: BlueprintStore, scope: str) -> PackagePreview:
    nodes = package.definition.nodes
    inputs = {k for node in nodes for k in node.depends_on}
    cases = package.suite.cases if package.suite else []
    available = {(m["id"], m["revision"]) for m in blueprints.profiles(scope).metadata()}
    refs = [
        PackageProfile(id=key, revision=revision, available=(key, revision) in available)
        for key, revision in package.profiles
    ]
    return PackagePreview(
        package=package,
        summary=PackageSummary(
            name=package.definition.name,
            nodes=len(nodes),
            edges=sum(len(node.depends_on) for node in nodes),
            outputs=[node.id for node in nodes if node.id not in inputs],
            cases=len(cases),
            checks=sum(len(case.checks) for case in cases),
            bytes=len(package.to_json().encode()),
            profiles=refs,
            can_import=all(p.available for p in refs),
        ),
    )


def _workflow(db: sqlite3.Connection, scope: str, workflow_id: str) -> sqlite3.Row:
    row = db.execute(
        "SELECT * FROM studio_blueprints WHERE workspace=? AND workflow_id=?", (scope, workflow_id)
    ).fetchone()
    if not row:
        raise HTTPException(404, "Workflow unavailable.")
    return row


def _save(
    settings: StudioSettings, blueprints: BlueprintStore, person: Identity, request: ImportRequest
) -> dict:
    package = _read(settings, request.content, request.name)
    scope = person.workspace
    key = digest(request.request_key)
    signature = digest(package.model_dump())
    with settings.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute(
            """SELECT * FROM studio_package_imports WHERE workspace=? AND author=? AND request_hash=?""",
            (scope, person.user, key),
        ).fetchone()
        if prior:
            if prior["signature"] != signature:
                raise HTTPException(409, "This package request key belongs to different inputs.")
            # Return the originally imported versions, even if either was edited later.
            return {
                "workflow": _entry(_workflow(db, scope, prior["workflow_id"])),
                "suite": _suite(_find_suite(db, scope, prior["suite_id"], 1))
                if prior["suite_id"]
                else None,
            }

        flow = blueprints.publish_in(
            db, person, PublishRequest(definition=package.definition, request_key=uuid4().hex)
        )
        suite = None
        if package.suite:
            suite = _publish_in(
                db,
                settings,
                person,
                SaveSuite(
                    name=package.suite.name,
                    cases=package.suite.cases,
                    blueprint_id=flow["blueprint_id"],
                ),
            )
        db.execute(
            """INSERT INTO studio_package_imports
               (workspace,author,request_hash,signature,workflow_id,suite_id) VALUES(?,?,?,?,?,?)""",
            (scope, person.user, key, signature, flow["id"], suite["id"] if suite else None),
        )
        settings.audit(db, person, "package.imported", flow["id"])
        return {"workflow": flow, "suite": suite}


def mount_packages(
    app: Any, settings: StudioSettings, authorize: Callable, blueprints: BlueprintStore
) -> None:
    with settings.connect() as db:
        db.executescript(_SCHEMA)
    router = APIRouter(prefix="/studio/api/packages")
    viewer = Depends(authorize("viewer"))
    operator = Depends(authorize("operator"))

    @router.get("/starters")
    def starters(person: Identity = viewer) -> dict:
        directory = files("runefleet").joinpath("starters")
        entries = []
        for slug in ("support-handoff", "launch-review", "editorial-brief"):
            source = directory.joinpath(slug + ".runefleet.json")
            package = WorkflowPackage.from_json(source.read_bytes())
            if any(settings.redact(value) != value for value in (slug, *package.text_fields())):
                continue
            preview = _preview(package, blueprints, person.workspace)
            entries.append({"slug": slug, **preview.model_dump()})
        return {"starters": entries}

    @router.get("/export")
    def export(
        workflow_id: Annotated[str, Query(pattern=r"^bp-[a-f0-9]{32}-v[1-9][0-9]{0,9}$")],
        suite_id: Annotated[str | None, Query(pattern=r"^[a-f0-9]{32}$")] = None,
        suite_version: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
        person: Identity = viewer,
    ) -> PackagePreview:
        if (suite_id is None) != (suite_version is None):
            raise HTTPException(422, "Supply a suite ID and version together.")
        with settings.connect() as db:
            db.execute("BEGIN")
            flow = _workflow(db, person.workspace, workflow_id)
            suite = None
            if suite_id is not None:
                row = _find_suite(db, person.workspace, suite_id, suite_version)
                if row["blueprint_id"] != flow["blueprint_id"]:
                    raise HTTPException(409, "This suite belongs to another workflow.")
                suite = json.loads(row["definition"])
        try:
            package = WorkflowPackage.create(json.loads(flow["definition"]), suite)
        except ValidationError:
            raise HTTPException(
                422,
                "The workflow and suite are incompatible. Check the agent IDs or export the workflow alone.",
            ) from None
        return _preview(_public(settings, package), blueprints, person.workspace)

    @router.post("/preview")
    def preview(request: PreviewRequest, person: Identity = viewer) -> PackagePreview:
        return _preview(
            _read(settings, request.content, request.name), blueprints, person.workspace
        )

    @router.post("/diff")
    def diff(request: DiffRequest, person: Identity = viewer) -> PackageDiff:
        return _read(settings, request.before).compare(_read(settings, request.after))

    @router.post("/import", status_code=201)
    def save(request: ImportRequest, person: Identity = operator) -> dict:
        return _save(settings, blueprints, person, request)

    app.include_router(router)

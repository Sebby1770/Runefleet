"""Small synchronous client for Runefleet Studio, using Python's HTTP transport.

All requests go directly to one configured server. Redirects and environment
proxies are never followed. Writes are never retried implicitly.
"""

from __future__ import annotations

import ipaddress
import json
import math
import re
import time
from collections.abc import Sequence
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from typing import Literal, TypeVar
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import RunefleetError, __version__

_MAX_RESPONSE = 16 * 1024 * 1024
Action = Literal["promote", "rollback", "pause", "resume"]
Status = Literal["queued", "running", "completed", "failed", "cancelled"]


class FleetError(RunefleetError):
    """Transport or protocol failure. HTTP rejections include a status code."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class _Snapshot(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, allow_inf_nan=False)


class Candidate(_Snapshot):
    report_id: str
    blueprint_id: str
    tested_at: float
    workflow_id: str
    workflow_version: int
    workflow_name: str
    suite_id: str
    suite_name: str
    suite_version: int
    requires_agents: bool
    passed: int
    total: int
    checks_passed: int
    checks_total: int


class Deployment(Candidate):
    name: str
    revision: int
    action: Action
    paused: bool
    author: str
    created: float
    report_available: bool
    target_revision: int | None


class DeploymentIndex(_Snapshot):
    candidates: list[Candidate]
    deployments: list[Deployment]


class RecentRun(_Snapshot):
    id: str
    status: Status
    revision: int
    workflow_id: str
    workflow_name: str
    started: int


class DeploymentDetail(_Snapshot):
    deployment: Deployment
    history: list[Deployment]
    runs: list[RecentRun]


class Node(_Snapshot):
    status: str
    output: str | None = Field(default=None, repr=False)
    error: str | None = None
    duration: float | None = None
    tokens: int | None = None
    cost_usd: float | None = None


class Run(_Snapshot):
    id: str
    name: str
    started: int
    attempt: int
    actor: str
    prompt: str = Field(repr=False)
    status: Status
    workflow_id: str
    deployment: str | None = None
    deployment_revision: int | None = None
    duration: float
    error: str | None
    nodes: dict[str, Node]

    @property
    def done(self) -> bool:
        return self.status not in {"running", "queued"}

    @property
    def outputs(self) -> dict[str, str]:
        """Completed text outputs indexed by workflow node ID."""
        return {
            key: node.output
            for key, node in self.nodes.items()
            if node.status == "completed" and node.output is not None
        }


class BatchRow(_Snapshot):
    status: Status | Literal["expired"]
    run_id: str | None = None
    prompt: str | None = Field(default=None, repr=False)
    outputs: dict[str, str | None] = Field(default_factory=dict, repr=False)
    error: str | None = None
    duration: float | None = None
    tokens: int | None = None
    cost_usd: float | None = None


class BatchSummary(_Snapshot):
    id: str
    author: str
    created: float
    name: str
    workflow_id: str
    workflow_name: str
    version: int
    total: int
    queued: int
    running: int
    completed: int
    failed: int
    cancelled: int
    expired: int

    @property
    def done(self) -> bool:
        return self.queued == self.running == 0


class Batch(BatchSummary):
    rows: list[BatchRow]
    output_ids: list[str]


class BatchIndex(_Snapshot):
    limit: int
    batches: list[BatchSummary]


_Result = TypeVar("_Result", bound=_Snapshot)
_Job = TypeVar("_Job", Run, Batch)


def _timeout(value: float) -> float:
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValueError("A timeout must be a positive, finite number of seconds.")
    return value


def _key(value: str) -> str:
    if not re.fullmatch(r"\S{1,160}", value):
        raise ValueError("Use a request key of 1 to 160 non-whitespace characters.")
    return value


def _path(collection: str, key: str) -> str:
    # API identifiers are single, unescaped path segments.
    pattern = r"[a-z][a-z0-9]*(-[a-z0-9]+)*" if collection == "deployments" else r"[a-f0-9]{32}"
    if len(key) > 48 or not re.fullmatch(pattern, key):
        raise ValueError(f"Invalid identifier for {collection}.")
    return f"/{collection}/{key}"


class FleetClient:
    """Call a Studio server by origin and optional mount prefix, excluding /studio."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        *,
        token: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        if re.search(r"[^!-~]|[\\?#@%]", base_url):
            raise ValueError("Use a server URL without credentials, query or fragment.")
        url = urlsplit(base_url)
        if not url.hostname or url.scheme not in ("https", "http") or url.port == 0:
            raise ValueError("Expected an HTTP or HTTPS server URL.")
        host = url.hostname
        if url.scheme == "http":
            # Resolve localhost locally so an HTTP bearer token cannot leave this machine.
            if host == "localhost":
                host = "127.0.0.1"
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                loopback = False
            if not loopback:
                raise ValueError("Use HTTPS outside loopback.")
        prefix = url.path.rstrip("/")
        if any(
            part in (".", "..") or not re.fullmatch(r"[\w.~-]+", part)
            for part in prefix.split("/")[1:]
        ):
            raise ValueError("Invalid server mount prefix.")
        if token is not None and not re.fullmatch(r"[!-~]+", token):
            raise ValueError("Invalid bearer token.")
        self._host = host
        self._port = url.port
        self._prefix = prefix + "/studio/api"
        self._https = url.scheme == "https"
        self._token = token
        self._timeout = _timeout(timeout)

    def _request(
        self,
        model: type[_Result],
        path: str,
        payload: dict[str, object] | None = None,
        *,
        remaining: float | None = None,
    ) -> _Result:
        headers = {"Accept": "application/json", "User-Agent": f"Runefleet/{__version__}"}
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        data = None
        if payload is not None:
            data = json.dumps(payload, allow_nan=False).encode()
            headers["Content-Type"] = "application/json"
        timeout = self._timeout if remaining is None else min(remaining, self._timeout)
        transport = HTTPSConnection if self._https else HTTPConnection
        connection = transport(self._host, self._port, timeout=timeout)
        try:
            connection.request(
                "GET" if data is None else "POST", self._prefix + path, data, headers
            )
            with connection.getresponse() as response:
                if not 200 <= response.status < 300:
                    # Avoid disclosing tokens, prompts or echoed validation inputs.
                    raise FleetError(
                        f"Studio returned HTTP {response.status}.", status=response.status
                    )
                raw = response.read(_MAX_RESPONSE + 1)
                if len(raw) > _MAX_RESPONSE:
                    raise FleetError("Studio response exceeds 16 MiB.")
                return model.model_validate_json(raw)
        except ValidationError:
            raise FleetError("Unexpected Studio response.") from None
        except TimeoutError:
            raise TimeoutError("Studio request timed out.") from None
        except (HTTPException, OSError):
            raise FleetError("Unable to reach Studio.") from None
        finally:
            connection.close()

    def deployments(self) -> DeploymentIndex:
        return self._request(DeploymentIndex, "/deployments")

    def deployment(self, name: str) -> DeploymentDetail:
        return self._request(DeploymentDetail, _path("deployments", name))

    def change(
        self,
        name: str,
        action: Action,
        *,
        base_revision: int,
        request_key: str,
        report_id: str | None = None,
        target_revision: int | None = None,
    ) -> Deployment:
        """Use a report ID to promote or an earlier promotion revision to roll back."""
        return self._request(
            Deployment,
            _path("deployments", name),
            {
                "action": action,
                "base_revision": base_revision,
                "request_key": _key(request_key),
                "report_id": report_id,
                "target_revision": target_revision,
            },
        )

    def submit(
        self, name: str, prompt: str, *, request_key: str, expected_revision: int | None = None
    ) -> Run:
        """Submit one durable run. Reuse its request key only for identical retries."""
        return self._request(
            Run,
            _path("deployments", name) + "/runs",
            {
                "prompt": prompt,
                "request_key": _key(request_key),
                "expected_revision": expected_revision,
            },
        )

    def run(self, run_id: str) -> Run:
        return self._request(Run, _path("runs", run_id))

    def cancel_run(self, run_id: str) -> Run:
        return self._request(Run, _path("runs", run_id) + "/cancel", {})

    def batches(self) -> BatchIndex:
        return self._request(BatchIndex, "/batches")

    def batch(self, batch_id: str) -> Batch:
        return self._request(Batch, _path("batches", batch_id))

    def submit_batch(
        self, workflow_id: str, prompts: Sequence[str], *, name: str, request_key: str
    ) -> Batch:
        """Submit an ordered batch against one pinned Builder version."""
        if isinstance(prompts, (str, bytes)):
            raise ValueError("Pass a sequence of prompts, one per row.")
        return self._request(
            Batch,
            "/batches",
            {
                "workflow_id": workflow_id,
                "prompts": list(prompts),
                "name": name,
                "request_key": _key(request_key),
            },
        )

    def cancel_batch(self, batch_id: str) -> Batch:
        return self._request(Batch, _path("batches", batch_id) + "/cancel", {})

    def _wait(self, model: type[_Job], path: str, timeout: float) -> _Job:
        deadline = time.monotonic() + _timeout(timeout)
        while (remaining := deadline - time.monotonic()) > 0:
            state = self._request(model, path, remaining=remaining)
            if state.done:
                return state
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))
        raise TimeoutError("Stopped waiting for Studio. The work was not cancelled.")

    def wait_run(self, run_id: str, *, timeout: float = 60.0) -> Run:
        return self._wait(Run, _path("runs", run_id), timeout)

    def wait_batch(self, batch_id: str, *, timeout: float = 60.0) -> Batch:
        return self._wait(Batch, _path("batches", batch_id), timeout)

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
from urllib.parse import urlencode, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import RunefleetError, __version__
from .packages import PackageImport, PackagePreview, WorkflowPackage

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


ScheduleAction = Literal["pause", "resume", "stop", "rebind"]


class SchedulePreview(_Snapshot):
    preview: list[float]
    server_time: float
    requires_agents: bool
    workflow_name: str
    workflow_version: int


class ScheduleRun(_Snapshot):
    number: int
    revision: int
    scheduled_at: float
    dispatched_at: float
    skipped: int
    run_id: str | None
    status: Status | Literal["expired"]


class ScheduleSummary(_Snapshot):
    id: str
    name: str
    author: str
    owner: str
    created: float
    endpoint: str
    revision: int
    version: int
    workflow_id: str
    workflow_name: str
    workflow_version: int
    requires_agents: bool
    start_at: float
    interval_seconds: int
    max_runs: int
    dispatched: int
    skipped: int
    next_at: float | None
    status: Literal["scheduled", "paused", "blocked", "stopped", "completed"]
    reason: str | None
    requires_rebind: bool


class Schedule(ScheduleSummary):
    enabled: bool
    prompt: str = Field(repr=False)
    occurrences: list[ScheduleRun]
    preview: list[float]


class ScheduleIndex(_Snapshot):
    schedules: list[ScheduleSummary]
    server_time: float
    enabled: bool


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


class HealthPolicy(_Snapshot):
    version: int
    author: str | None
    created: float | None
    required_text: str = Field(repr=False)
    forbidden_text: str = Field(repr=False)
    require_output: bool
    max_latency_ms: int | None
    max_cost_usd: float | None


HealthVerdict = Literal["pass", "breach", "active", "cancelled"]


class HealthRun(_Snapshot):
    id: str
    revision: int
    workflow_version: int
    workflow_id: str
    started: float
    finished: float | None
    status: Status
    duration_ms: float
    cost_usd: float | None
    verdict: HealthVerdict
    reasons: list[str]
    triage: Literal["acknowledged", "resolved"] | None
    schedule_id: str | None
    schedule_number: int | None


class HealthIncident(_Snapshot):
    token: str
    status: Literal["open", "acknowledged"]
    count: int
    opened: float
    updated: float
    latest_run_id: str
    reasons: list[str]
    acknowledged_by: str | None


class HealthAction(_Snapshot):
    action: Literal["acknowledge", "resolve"]
    author: str
    created: float
    note: str = Field(repr=False)
    policy_version: int
    count: int
    latest_run_id: str


class HealthRevision(_Snapshot):
    revision: int
    workflow_version: int
    total: int
    passed: int
    breached: int
    active: int
    cancelled: int
    pass_pct: float | None
    p95_ms: float | None


class HealthSummary(HealthRevision):
    name: str
    workflow_name: str
    workflow_id: str
    paused: bool
    health: Literal["healthy", "degraded", "idle"]
    policy: HealthPolicy
    incident: HealthIncident | None
    partial: bool
    last_run: HealthRun | None
    recent_verdicts: list[HealthVerdict]


class HealthIndex(_Snapshot):
    as_of: float
    partial: bool
    endpoints: list[HealthSummary]


class EndpointHealth(HealthSummary):
    as_of: float
    runs: list[HealthRun]
    revisions: list[HealthRevision]
    history: list[HealthAction]
    policies: list[HealthPolicy]


class EndpointStatus(_Snapshot):
    name: str
    revision: int
    paused: bool
    health: Literal["healthy", "degraded", "idle"]
    total: int
    passed: int
    breached: int
    p95_ms: float | None
    partial: bool
    incident: Literal["open", "acknowledged"] | None
    unresolved: int


class ScheduleStatus(_Snapshot):
    name: str
    endpoint: str
    revision: int
    status: Literal["scheduled", "blocked", "paused"]
    next_at: float | None
    dispatched: int
    max_runs: int


class StatusReport(_Snapshot):
    """Public fields for the operator report. No task content or credentials."""

    as_of: float
    partial: bool
    enabled: bool
    unresolved: int
    blocked: int
    endpoints: list[EndpointStatus]
    schedules: list[ScheduleStatus]

    @property
    def needs_attention(self) -> bool:
        return self.partial or bool(self.unresolved or self.blocked)


class PolicyStats(_Snapshot):
    total: int
    passed: int
    breached: int
    active: int
    cancelled: int
    pass_pct: float | None
    p95_ms: float | None


class PolicyImpact(HealthRun):
    draft_verdict: HealthVerdict
    draft_reasons: list[str]
    change: Literal["new_breach", "cleared", "changed_reasons", "unchanged"]


class PolicyPreview(_Snapshot):
    as_of: float
    name: str
    revision: int
    base_version: int
    partial: bool
    current: PolicyStats
    draft: PolicyStats
    new_breaches: int
    cleared: int
    changed_reasons: int
    runs: list[PolicyImpact]


class RehearsalVersion(_Snapshot):
    id: str
    version: int
    name: str
    available: bool
    uses_profiles: bool


class RehearsalRequest(HealthRun):
    prompt: str = Field(repr=False)
    selectable: bool
    blocked_reason: str | None


class RehearsalSource(_Snapshot):
    endpoint: str
    revision: int
    workflow_id: str
    workflow_version: int
    workflow_name: str
    blueprint_id: str
    paused: bool
    policy: HealthPolicy
    versions: list[RehearsalVersion]
    runs: list[RehearsalRequest]
    partial: bool
    limit: int


class RehearsalStats(PolicyStats):
    expired: int
    cost_usd: float | None


class RehearsalObservation(_Snapshot):
    id: str | None
    revision: int | None
    workflow_id: str | None
    workflow_version: int | None
    started: float | None
    finished: float | None
    status: Status | Literal["expired"]
    duration_ms: float | None
    cost_usd: float | None
    verdict: HealthVerdict | Literal["expired"]
    reasons: list[str]
    outputs: dict[str, str] = Field(repr=False)
    truncated: bool


class RehearsalPair(_Snapshot):
    prompt: str | None = Field(repr=False)
    baseline: RehearsalObservation
    candidate: RehearsalObservation
    change: Literal["pending", "incomplete", "improvement", "regression", "unchanged"]
    output_changed: bool | None


class RehearsalSummary(_Snapshot):
    id: str
    name: str
    author: str
    created: float
    endpoint: str
    revision: int
    policy_version: int
    workflow_id: str
    workflow_version: int
    workflow_name: str
    blueprint_id: str
    candidate_id: str
    candidate_version: int
    stale: bool
    status: Literal["queued", "running", "completed", "cancelled", "expired"]
    verdict: Literal["pending", "pass", "hold"]
    total: int
    finished: int
    regressions: int
    improvements: int
    unchanged_breaches: int
    changed_outputs: int
    baseline: RehearsalStats
    candidate: RehearsalStats

    @property
    def done(self) -> bool:
        return self.finished == self.total

    @property
    def passes_check(self) -> bool:
        """A historical pass cannot certify a changed deployment or policy."""
        return self.done and not self.stale and self.verdict == "pass"


class Rehearsal(RehearsalSummary):
    policy: HealthPolicy
    pairs: list[RehearsalPair]


class RehearsalIndex(_Snapshot):
    rehearsals: list[RehearsalSummary]
    partial: bool


class LaunchRules(_Snapshot):
    version: int
    require_rehearsal: bool
    min_samples: int
    max_age_hours: int | None
    require_approval: bool
    created: float | None
    author: str | None


Decision = Literal["approve", "reject", "withdraw"]


class LaunchReview(_Snapshot):
    id: str
    endpoint: str
    report_id: str
    workflow_id: str
    workflow_version: int
    revision: int
    rules_version: int
    policy_version: int
    rehearsal_id: str | None
    requested_by: str
    requested_at: float
    request_note: str = Field(repr=False)
    status: Literal["pending", "approved", "rejected", "withdrawn", "stale", "applied"]
    decision: Decision | None
    decided_by: str | None
    decided_at: float | None
    decision_note: str | None = Field(repr=False)
    applied_revision: int | None
    can_decide: bool
    can_withdraw: bool


class LaunchTarget(_Snapshot):
    deployment: Deployment
    rules: LaunchRules
    candidates: list[Candidate]


class LaunchIndex(_Snapshot):
    endpoints: list[LaunchTarget]
    reviews: list[LaunchReview]
    partial: bool


class LaunchDetail(LaunchTarget):
    reviews: list[LaunchReview]
    rules_history: list[LaunchRules]
    history: list[Deployment]
    partial: bool


class LaunchCheck(_Snapshot):
    key: Literal["tests", "rehearsal", "freshness", "approval"]
    label: str
    status: Literal["pass", "hold", "pending", "optional"]
    message: str


class AffectedSchedule(_Snapshot):
    id: str
    name: str
    state: str


class LaunchPreflight(_Snapshot):
    """Point-in-time checks. Promotion revalidates the evidence on the server."""

    as_of: float
    token: str = Field(repr=False)
    endpoint: str
    deployment: Deployment
    candidate: Candidate
    rules: LaunchRules
    policy_version: int
    rehearsal: RehearsalSummary | None
    review: LaunchReview | None
    checks: list[LaunchCheck]
    schedules: list[AffectedSchedule]
    expires_at: float | None
    verdict: Literal["ready", "blocked", "review"]
    can_request: bool
    can_promote: bool


class ActivityBucket(_Snapshot):
    start: float
    end: float
    count: int


class ActivityEvent(_Snapshot):
    id: int
    at: float
    actor: str
    family: str
    action: str
    subject: str
    endpoint: str | None
    route: str | None


class ActivityPage(_Snapshot):
    as_of: float
    hours: int
    sampled: int
    partial: bool
    total: int
    next_before: int | None
    families: list[str]
    actors: list[str]
    actions: list[str]
    endpoints: list[str]
    buckets: list[ActivityBucket]
    events: list[ActivityEvent]


class ExperimentMetrics(_Snapshot):
    passed: int
    evaluated: int
    pass_pct: float | None
    p95_ms: float | None
    cost_usd: float | None
    tokens: int
    checks_passed: int
    checks_total: int


class ExperimentCheck(_Snapshot):
    node: str
    kind: str
    value: str = Field(repr=False)
    passed: bool
    reason: str
    actual: str | None = Field(repr=False)
    truncated: bool


class ExperimentTrial(_Snapshot):
    run_id: str | None
    status: Status | Literal["expired"]
    duration_ms: float | None
    cost_usd: float | None
    tokens: int
    passed: bool | None
    reasons: list[str]
    checks: list[ExperimentCheck]


class ExperimentCase(_Snapshot):
    name: str
    prompt: str = Field(repr=False)
    change: Literal["pending", "unchanged", "regression", "improvement", "flaky", "incomplete"]
    baseline: list[ExperimentTrial]
    candidate: list[ExperimentTrial]


class ExperimentSummary(_Snapshot):
    id: str
    name: str
    author: str
    created: float
    blueprint_id: str
    workflow_name: str
    baseline_id: str
    candidate_id: str
    baseline_version: int
    candidate_version: int
    suite_id: str
    suite_version: int
    suite_name: str
    repeats: int
    max_latency_ms: int | None
    max_cost_usd: float | None
    status: Literal["queued", "running", "completed", "cancelled", "expired"]
    total: int
    finished: int
    queued: int
    running: int
    completed: int
    failed: int
    cancelled: int
    expired: int
    verdict: Literal["pending", "pass", "hold"]
    reasons: list[str]
    regressions: int
    improvements: int
    flaky: int
    baseline: ExperimentMetrics
    candidate: ExperimentMetrics
    report_id: str | None

    @property
    def done(self) -> bool:
        return self.finished == self.total


class Experiment(ExperimentSummary):
    cases: list[ExperimentCase]


class ExperimentIndex(_Snapshot):
    limit: int
    experiments: list[ExperimentSummary]


class ExperimentReport(_Snapshot):
    report_id: str


_Result = TypeVar("_Result", bound=BaseModel)
_Job = TypeVar("_Job", Run, Batch, Experiment, Rehearsal)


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
    pattern = (
        r"[a-z][a-z0-9]*(-[a-z0-9]+)*"
        if collection in ("deployments", "health", "rehearsals/source", "launches")
        else r"[a-f0-9]{32}"
    )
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

    def launches(self) -> LaunchIndex:
        """List endpoints, eligible alternatives and recent launch reviews."""
        return self._request(LaunchIndex, "/launches")

    def launch(self, endpoint: str) -> LaunchDetail:
        return self._request(LaunchDetail, _path("launches", endpoint))

    def preflight(self, endpoint: str, report_id: str) -> LaunchPreflight:
        """Evaluate a particular promotion without changing the deployment."""
        return self._request(
            LaunchPreflight, _path("launches", endpoint) + _path("preflight", report_id)
        )

    def set_launch_rules(
        self,
        endpoint: str,
        *,
        base_version: int,
        request_key: str,
        require_rehearsal: bool = False,
        min_samples: int = 1,
        max_age_hours: int | None = None,
        require_approval: bool = False,
    ) -> LaunchRules:
        """Replace all endpoint safeguards as an administrator. Omitted fields reset."""
        return self._request(
            LaunchRules,
            _path("launches", endpoint) + "/rules",
            {
                "base_version": base_version,
                "require_rehearsal": require_rehearsal,
                "min_samples": min_samples,
                "max_age_hours": max_age_hours,
                "require_approval": require_approval,
                "request_key": _key(request_key),
            },
        )

    def request_launch_review(
        self, preflight: LaunchPreflight, *, note: str, request_key: str
    ) -> LaunchReview:
        """Request an independent review for the exact evidence just inspected."""
        return self._request(
            LaunchReview,
            _path("launches", preflight.endpoint) + "/reviews",
            {
                "report_id": preflight.candidate.report_id,
                "token": preflight.token,
                "note": note,
                "request_key": _key(request_key),
            },
        )

    def decide_launch(
        self,
        endpoint: str,
        review_id: str,
        action: Decision,
        *,
        note: str,
        request_key: str,
    ) -> LaunchReview:
        """Approve, reject or withdraw a review without promoting a workflow."""
        return self._request(
            LaunchReview,
            _path("launches", endpoint) + _path("reviews", review_id),
            {"action": action, "note": note, "request_key": _key(request_key)},
        )

    def activity(
        self,
        *,
        hours: Literal[24, 168, 720, 2160] = 168,
        limit: int = 40,
        before: int | None = None,
        as_of: float | None = None,
        family: str | None = None,
        actor: str | None = None,
        action: str | None = None,
        endpoint: str | None = None,
        q: str | None = None,
        bucket: int | None = None,
        fit: bool = False,
    ) -> ActivityPage:
        """Read one page of workspace events. Reuse as_of when following next_before."""
        filters = {
            "hours": hours,
            "limit": limit,
            "before": before,
            "as_of": as_of,
            "family": family,
            "actor": actor,
            "action": action,
            "endpoint": endpoint,
            "q": q,
            "bucket": bucket,
            "fit": "true" if fit else None,
        }
        query = urlencode({key: val for key, val in filters.items() if val is not None})
        return self._request(ActivityPage, "/activity?" + query)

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
        launch_token: str | None = None,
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
                **({"launch_token": launch_token} if launch_token is not None else {}),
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

    def schedules(self) -> ScheduleIndex:
        return self._request(ScheduleIndex, "/schedules")

    def schedule(self, schedule_id: str) -> Schedule:
        return self._request(Schedule, _path("schedules", schedule_id))

    def preview_schedule(
        self,
        endpoint: str,
        prompt: str,
        *,
        name: str,
        expected_revision: int,
        start_at: float | None = None,
        interval_seconds: int = 0,
        max_runs: int = 1,
    ) -> SchedulePreview:
        """Validate the plan and preview up to five UTC times without scheduling work."""
        return self._request(
            SchedulePreview,
            "/schedules/preview",
            {
                "name": name,
                "endpoint": endpoint,
                "prompt": prompt,
                "expected_revision": expected_revision,
                "start_at": start_at,
                "interval_seconds": interval_seconds,
                "max_runs": max_runs,
            },
        )

    def create_schedule(
        self,
        endpoint: str,
        prompt: str,
        *,
        name: str,
        expected_revision: int,
        request_key: str,
        start_at: float | None = None,
        interval_seconds: int = 0,
        max_runs: int = 1,
    ) -> Schedule:
        """Schedule a bounded set of requests. Omit start_at to begin immediately."""
        return self._request(
            Schedule,
            "/schedules",
            {
                "name": name,
                "endpoint": endpoint,
                "prompt": prompt,
                "expected_revision": expected_revision,
                "start_at": start_at,
                "interval_seconds": interval_seconds,
                "max_runs": max_runs,
                "request_key": _key(request_key),
            },
        )

    def change_schedule(
        self,
        schedule_id: str,
        action: ScheduleAction,
        *,
        base_version: int,
        request_key: str,
        expected_revision: int | None = None,
    ) -> Schedule:
        """A rebind explicitly authorizes the current endpoint revision under your identity."""
        return self._request(
            Schedule,
            _path("schedules", schedule_id),
            {
                "action": action,
                "base_version": base_version,
                "request_key": _key(request_key),
                "expected_revision": expected_revision,
            },
        )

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

    def rehearsal_source(self, endpoint: str) -> RehearsalSource:
        """Review recent requests and candidate versions without starting any runs."""
        return self._request(RehearsalSource, _path("rehearsals/source", endpoint))

    def rehearsals(
        self, *, endpoint: str | None = None, candidate_id: str | None = None, limit: int = 30
    ) -> RehearsalIndex:
        """List recent rehearsals, optionally filtering before applying the result limit."""
        if isinstance(limit, bool) or not 1 <= limit <= 30:
            raise ValueError("Choose a rehearsal limit between 1 and 30.")
        query = {"limit": str(limit)}
        if endpoint is not None:
            query["endpoint"] = endpoint
        if candidate_id is not None:
            query["candidate_id"] = candidate_id
        return self._request(RehearsalIndex, "/rehearsals?" + urlencode(query))

    def rehearsal(self, rehearsal_id: str) -> Rehearsal:
        return self._request(Rehearsal, _path("rehearsals", rehearsal_id))

    def submit_rehearsal(
        self,
        endpoint: str,
        candidate_id: str,
        run_ids: Sequence[str],
        *,
        name: str,
        expected_revision: int,
        policy_version: int,
        request_key: str,
    ) -> Rehearsal:
        """Run the candidate once per selected request. Providers and tools can be invoked."""
        if isinstance(run_ids, (str, bytes)) or not 1 <= len(run_ids) <= 10:
            raise ValueError("Select between 1 and 10 recorded requests.")
        if len(set(run_ids)) != len(run_ids):
            raise ValueError("Choose distinct recorded requests.")
        return self._request(
            Rehearsal,
            "/rehearsals",
            {
                "endpoint": endpoint,
                "candidate_id": candidate_id,
                "run_ids": list(run_ids),
                "name": name,
                "expected_revision": expected_revision,
                "policy_version": policy_version,
                "request_key": _key(request_key),
            },
        )

    def cancel_rehearsal(self, rehearsal_id: str) -> Rehearsal:
        return self._request(Rehearsal, _path("rehearsals", rehearsal_id) + "/cancel", {})

    def wait_rehearsal(self, rehearsal_id: str, *, timeout: float = 60.0) -> Rehearsal:
        return self._wait(Rehearsal, _path("rehearsals", rehearsal_id), timeout)

    def experiments(self) -> ExperimentIndex:
        """Fetch recent paired evaluations and the maximum number of runs per submission."""
        return self._request(ExperimentIndex, "/experiments")

    def experiment(self, experiment_id: str) -> Experiment:
        return self._request(Experiment, _path("experiments", experiment_id))

    def submit_experiment(
        self,
        baseline_id: str,
        candidate_id: str,
        *,
        suite_id: str,
        suite_version: int,
        name: str,
        request_key: str,
        repeats: int = 1,
        max_latency_ms: int | None = None,
        max_cost_usd: float | None = None,
    ) -> Experiment:
        """Queue two runs per case and repeat, pinned to a specific suite revision."""
        return self._request(
            Experiment,
            "/experiments",
            {
                "baseline_id": baseline_id,
                "candidate_id": candidate_id,
                "name": name,
                "suite_id": suite_id,
                "suite_version": suite_version,
                "repeats": repeats,
                "max_latency_ms": max_latency_ms,
                "max_cost_usd": max_cost_usd,
                "request_key": _key(request_key),
            },
        )

    def cancel_experiment(self, experiment_id: str) -> Experiment:
        return self._request(Experiment, _path("experiments", experiment_id) + "/cancel", {})

    def wait_experiment(self, experiment_id: str, *, timeout: float = 60.0) -> Experiment:
        return self._wait(Experiment, _path("experiments", experiment_id), timeout)

    def experiment_report(self, experiment_id: str) -> ExperimentReport:
        """Create or fetch the passing candidate's Test lab report without deploying."""
        return self._request(ExperimentReport, _path("experiments", experiment_id) + "/report", {})

    def export_package(
        self, workflow_id: str, *, suite_id: str | None = None, suite_version: int | None = None
    ) -> PackagePreview:
        """Export a saved version, optionally including one pinned test suite."""
        if (suite_id is None) != (suite_version is None):
            raise ValueError("Specify both suite_id and suite_version or neither.")
        query = {"workflow_id": workflow_id}
        if suite_id is not None:
            query.update(suite_id=suite_id, suite_version=str(suite_version))
        return self._request(PackagePreview, "/packages/export?" + urlencode(query))

    def preview_package(
        self, package: WorkflowPackage, *, name: str | None = None
    ) -> PackagePreview:
        """Verify profile bindings and workspace policy without saving a copy."""
        return self._request(
            PackagePreview,
            "/packages/preview",
            {
                "content": package.to_json(),
                "name": name,
            },
        )

    def import_package(
        self, package: WorkflowPackage, *, request_key: str, name: str | None = None
    ) -> PackageImport:
        """Save a separate copy. This operation does not execute agents or publish an endpoint."""
        return self._request(
            PackageImport,
            "/packages/import",
            {
                "content": package.to_json(),
                "name": name,
                "request_key": _key(request_key),
            },
        )

    def status(self) -> StatusReport:
        """Fetch a single read-only snapshot of endpoint checks and pending schedules."""
        return self._request(StatusReport, "/status")

    def health(self) -> HealthIndex:
        """Read deployment health in the current workspace."""
        return self._request(HealthIndex, "/health")

    def endpoint_health(self, name: str) -> EndpointHealth:
        """Get recent requests, policy checks, incident and triage history."""
        return self._request(EndpointHealth, _path("health", name))

    def preview_policy(
        self,
        name: str,
        *,
        base_version: int,
        required_text: str = "",
        forbidden_text: str = "",
        require_output: bool = True,
        max_latency_ms: int | None = None,
        max_cost_usd: float | None = None,
    ) -> PolicyPreview:
        """Compare proposed checks with the current policy on the same retained requests."""
        return self._request(
            PolicyPreview,
            _path("health", name) + "/preview",
            {
                "base_version": base_version,
                "required_text": required_text,
                "forbidden_text": forbidden_text,
                "require_output": require_output,
                "max_latency_ms": max_latency_ms,
                "max_cost_usd": max_cost_usd,
            },
        )

    def set_policy(
        self,
        name: str,
        *,
        base_version: int,
        required_text: str = "",
        forbidden_text: str = "",
        require_output: bool = True,
        max_latency_ms: int | None = None,
        max_cost_usd: float | None = None,
    ) -> HealthPolicy:
        """Replace all checks for an endpoint and re-evaluate its recent requests."""
        return self._request(
            HealthPolicy,
            _path("health", name) + "/policy",
            {
                "base_version": base_version,
                "required_text": required_text,
                "forbidden_text": forbidden_text,
                "require_output": require_output,
                "max_latency_ms": max_latency_ms,
                "max_cost_usd": max_cost_usd,
            },
        )

    def triage(
        self,
        name: str,
        action: Literal["acknowledge", "resolve"],
        *,
        token: str,
        note: str = "",
    ) -> HealthAction:
        """Act on the incident snapshot identified by its current token."""
        return self._request(
            HealthAction,
            _path("health", name) + "/triage",
            {"action": action, "token": token, "note": note},
        )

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

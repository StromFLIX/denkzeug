#!/usr/bin/env python3
"""Run local pre-push checks and silently watch GitHub CI + Staging Deploy via MCP.

Designed for coding agents inside Denkzeug sandboxes so deploying to ``main``
takes one command instead of dozens of LLM polling turns:

1. Local pre-push gate (fail-fast):
   - ``uv run ruff check .``
   - ``uv run ruff format --check .``
   - ``uv run ty check``
   - ``python3 scripts/image_context.py --check-lock``
   - ``python3 scripts/sync_rust_broker_staging.py --check``
   - ``python3 scripts/sync_brand.py --check``
   - Targeted ``uv run pytest`` (explicit ``--pytest`` paths or inferred from diff)
   - Path-aware frontend checks when ``services/frontend/`` is touched and installed

2. Optional ``--push`` (never force-pushes; refuses dirty worktrees by default).

3. Silent CI -> Staging Deploy watcher over ``AGENTGATEWAY_URL/mcp``:
   - Uses existing gateway MCP permissions (no extra credentials).
   - Matches ``ci.yml`` and ``deploy.yml`` deterministically by ``head_sha``.
   - Patiently waits through ``deploy.yml`` queue contention across concurrent pushes.
   - Prints nothing while polling; reports only on completion, failure (with failed
     job log tails + Coolify deploy hint), or timeout (with resume command).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
MCP_PROTOCOL_VERSION = "2025-06-18"
DEFAULT_TIMEOUT_SECONDS = 3600
DEFAULT_POLL_INTERVAL_SECONDS = 25
DEFAULT_APPEAR_TIMEOUT_SECONDS = 300
MAX_CONSECUTIVE_POLL_ERRORS = 6
LOG_TAIL_LINES = 120
LOCAL_CMD_TIMEOUT_SECONDS = 600


class WatchError(RuntimeError):
    """Raised when watching fails due to configuration or persistent transport error."""


class McpHttpError(RuntimeError):
    def __init__(self, status: int, message: str, session_id: str | None) -> None:
        super().__init__(f"MCP HTTP {status}: {message}")
        self.status = status
        self.session_id = session_id


class McpClient:
    """Minimal stdlib MCP JSON-RPC client speaking to agentgateway."""

    def __init__(
        self,
        url: str | None = None,
        targets: list[str] | None = None,
        request_timeout: int = 60,
    ) -> None:
        gateway = (os.environ.get("AGENTGATEWAY_URL") or "http://agentgateway:4000").rstrip("/")
        self.url = url or os.environ.get("MCP_URL") or f"{gateway}/mcp"
        if not self.url.startswith(("http://", "https://")):
            raise WatchError(f"Unsupported MCP URL scheme: {self.url}")
        if targets is None:
            raw_targets = os.environ.get("NAUTIONETTE_MCP_TARGETS_JSON")
            if raw_targets:
                try:
                    parsed = json.loads(raw_targets)
                except json.JSONDecodeError as exc:
                    raise WatchError("Invalid NAUTIONETTE_MCP_TARGETS_JSON") from exc
                if isinstance(parsed, list) and all(isinstance(t, str) and t for t in parsed):
                    targets = sorted(set(parsed))
                elif parsed is not None:
                    raise WatchError("Expected a JSON list or null in NAUTIONETTE_MCP_TARGETS_JSON")
        self.targets = targets
        self.gateway_token = (os.environ.get("AGENT_GATEWAY_TOKEN") or "").strip()
        self.request_timeout = request_timeout
        self.session_id: str | None = None
        self._msg_id = 0
        self._connected = False

    def _base_headers(self) -> dict[str, str]:
        headers = {
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
            "mcp-protocol-version": MCP_PROTOCOL_VERSION,
        }
        if self.gateway_token:
            headers["authorization"] = f"Bearer {self.gateway_token}"
        if self.targets is not None:
            headers["x-nautionette-mcp-targets"] = ",".join(self.targets)
        if self.session_id:
            headers["mcp-session-id"] = self.session_id
        return headers

    @staticmethod
    def _parse_response_body(raw: str) -> dict[str, Any]:
        if not raw.strip():
            return {}
        if "event:" in raw or raw.startswith("data:"):
            data_lines = [
                line[5:].strip() for line in raw.splitlines() if line.startswith("data:") and line[5:].strip()
            ]
            if not data_lines:
                return {}
            # In SSE streams each JSON-RPC message is a data line; take the last complete JSON object.
            for candidate in reversed(data_lines):
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    continue
            return json.loads("".join(data_lines))
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}

    def _send(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        is_notification = method.startswith("notifications/")
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        if not is_notification:
            self._msg_id += 1
            payload["id"] = self._msg_id
        request_sid = self.session_id
        req = urllib.request.Request(  # noqa: S310
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers=self._base_headers(),
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.request_timeout) as resp:  # noqa: S310
                returned_sid = resp.headers.get("mcp-session-id")
                if returned_sid:
                    self.session_id = returned_sid
                if is_notification:
                    return {}
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            raise McpHttpError(exc.code, exc.reason or "HTTP error", request_sid) from exc
        except urllib.error.URLError as exc:
            raise WatchError(f"MCP transport unreachable at {self.url}: {exc.reason}") from exc

        parsed = self._parse_response_body(raw)
        if "error" in parsed and parsed["error"]:
            err = parsed["error"]
            code = err.get("code", "")
            msg = err.get("message", "JSON-RPC error")
            raise WatchError(f"MCP {method} failed (code={code}): {msg}")
        result = parsed.get("result")
        return result if isinstance(result, dict) else {}

    def connect(self) -> None:
        if self._connected:
            return
        self.session_id = None
        self._send(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "denkzeug-ship-and-watch", "version": "1.0.0"},
            },
        )
        self._send("notifications/initialized", {})
        self._connected = True

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.connect()
        try:
            result = self._send("tools/call", {"name": name, "arguments": arguments})
        except McpHttpError as exc:
            # All watcher calls are read-only; re-handshake once on stale session (400/404).
            if exc.session_id and exc.status in (400, 404):
                self._connected = False
                self.connect()
                result = self._send("tools/call", {"name": name, "arguments": arguments})
            else:
                raise WatchError(f"MCP tool {name} failed: {exc}") from exc

        if result.get("isError"):
            text = _extract_mcp_text(result)
            raise WatchError(f"MCP tool {name} returned error: {text[:400]}")
        text = _extract_mcp_text(result)
        if not text:
            return result
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    def close(self) -> None:
        if not self.session_id:
            return
        req = urllib.request.Request(  # noqa: S310
            self.url,
            headers=self._base_headers(),
            method="DELETE",
        )
        try:
            with urllib.request.urlopen(req, timeout=5):  # noqa: S310
                pass
        except (urllib.error.URLError, TimeoutError, OSError):
            return
        finally:
            self.session_id = None
            self._connected = False

    def __enter__(self) -> McpClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _extract_mcp_text(result: dict[str, Any]) -> str:
    content = result.get("content")
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        return "\n".join(parts).strip()
    return ""


@dataclass
class CheckResult:
    name: str
    command: list[str]
    ok: bool
    duration_seconds: float
    output_tail: str = ""


@dataclass
class WatchSummary:
    ok: bool
    status: str  # "success" | "failed" | "timeout"
    sha: str
    branch: str
    owner: str
    repo: str
    local_checks: list[CheckResult] = field(default_factory=list)
    ci_run: dict[str, Any] | None = None
    deploy_run: dict[str, Any] | None = None
    failure_stage: str | None = None
    failure_reason: str | None = None
    failed_jobs: list[dict[str, Any]] = field(default_factory=list)
    log_tail: str = ""
    coolify_hint: str = ""
    queue_info: dict[str, Any] | None = None
    elapsed_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "sha": self.sha,
            "branch": self.branch,
            "repository": f"{self.owner}/{self.repo}",
            "elapsed_seconds": round(self.elapsed_seconds, 1),
            "local_checks": [
                {
                    "name": c.name,
                    "ok": c.ok,
                    "duration_seconds": round(c.duration_seconds, 2),
                }
                for c in self.local_checks
            ],
            "ci_run": self.ci_run,
            "deploy_run": self.deploy_run,
            "failure_stage": self.failure_stage,
            "failure_reason": self.failure_reason,
            "failed_jobs": self.failed_jobs,
            "log_tail": self.log_tail,
            "coolify_hint": self.coolify_hint,
            "queue_info": self.queue_info,
        }


def _run_cmd(
    cmd: list[str],
    *,
    cwd: Path = REPO_ROOT,
    timeout: int = LOCAL_CMD_TIMEOUT_SECONDS,
) -> tuple[int, str]:
    proc = subprocess.run(  # noqa: S603
        cmd,
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
    )
    return proc.returncode, proc.stdout


def _tail_lines(text: str, max_lines: int = 80) -> str:
    lines = text.strip().splitlines()
    if len(lines) <= max_lines:
        return "\n".join(lines)
    return "\n".join(lines[-max_lines:])


def detect_repo_owner_name(cwd: Path = REPO_ROOT) -> tuple[str, str]:
    code, out = _run_cmd(["git", "remote", "get-url", "origin"], cwd=cwd, timeout=15)
    if code == 0:
        url = out.strip()
        match = re.search(r"github\.com[:/]([^/]+)/([^/.]+?)(?:\.git)?$", url)
        if match:
            return match.group(1), match.group(2)
    return "", ""


def detect_head_sha(cwd: Path = REPO_ROOT) -> str:
    code, out = _run_cmd(["git", "rev-parse", "HEAD"], cwd=cwd, timeout=15)
    if code != 0 or not out.strip():
        raise WatchError(f"Unable to resolve HEAD SHA: {out.strip()}")
    return out.strip()


def detect_changed_files(branch: str, cwd: Path = REPO_ROOT) -> list[str]:
    files: set[str] = set()
    # Compare against origin/<branch> if available; otherwise HEAD~1.
    for ref in (f"origin/{branch}...HEAD", "HEAD~1...HEAD"):
        code, out = _run_cmd(["git", "diff", "--name-only", ref], cwd=cwd, timeout=15)
        if code == 0:
            files.update(line.strip() for line in out.splitlines() if line.strip())
            break
    code, out = _run_cmd(["git", "status", "--porcelain"], cwd=cwd, timeout=15)
    if code == 0:
        for line in out.splitlines():
            if len(line) > 3:
                files.add(line[3:].strip().split(" -> ")[-1])
    return sorted(files)


def infer_pytest_targets(changed_files: list[str], cwd: Path = REPO_ROOT) -> list[str]:
    """Select fast, relevant pytest files from the diff plus core repo checks."""
    targets: list[str] = []
    seen: set[str] = set()

    def add(path: str) -> None:
        if path not in seen and (cwd / path).exists():
            seen.add(path)
            targets.append(path)

    for rel in changed_files:
        if rel.startswith("tests/") and rel.endswith(".py") and rel != "tests/worker/test_github_digest.py":
            add(rel)
            continue
        stem = Path(rel).stem
        if rel.startswith("services/backend/"):
            add(f"tests/backend/test_{stem}.py")
        elif rel.startswith("services/worker/"):
            add(f"tests/worker/test_{stem}.py")
        elif rel.startswith("services/workflow-mcp/"):
            add(f"tests/workflow_mcp/test_{stem}.py")
        elif rel.startswith("libs/"):
            add(f"tests/lib/test_{stem}.py")
        elif rel.startswith("scripts/"):
            add(f"tests/test_{stem}.py")

    # Always include the fast repository integrity tests that guard CI contracts.
    for core in (
        "tests/test_image_context.py",
        "tests/test_rust_broker_staging.py",
        "tests/test_branding.py",
    ):
        add(core)

    return targets


def run_local_checks(
    *,
    branch: str,
    pytest_args: list[str] | None = None,
    skip_tests: bool = False,
    skip_frontend: bool = False,
    cwd: Path = REPO_ROOT,
) -> tuple[bool, list[CheckResult]]:
    """Run fast local pre-push checks matching CI. Stops on first failure."""
    changed_files = detect_changed_files(branch, cwd=cwd)
    commands: list[tuple[str, list[str], Path]] = [
        ("ruff check", ["uv", "run", "ruff", "check", "."], cwd),
        ("ruff format", ["uv", "run", "ruff", "format", "--check", "."], cwd),
        ("ty check", ["uv", "run", "ty", "check"], cwd),
        ("image_context lock", [sys.executable, "scripts/image_context.py", "--check-lock"], cwd),
        ("rust broker sync", [sys.executable, "scripts/sync_rust_broker_staging.py", "--check"], cwd),
        ("brand sync", [sys.executable, "scripts/sync_brand.py", "--check"], cwd),
    ]

    if not skip_tests:
        targets = pytest_args if pytest_args else infer_pytest_targets(changed_files, cwd=cwd)
        if targets:
            commands.append(("pytest", ["uv", "run", "pytest", *targets], cwd))

    frontend_touched = any(f.startswith("services/frontend/") for f in changed_files)
    frontend_dir = cwd / "services" / "frontend"
    if frontend_touched and not skip_frontend and (frontend_dir / "node_modules").is_dir():
        commands.append(("frontend npm test", ["npm", "test"], frontend_dir))
        commands.append(("frontend npm build", ["npm", "run", "build"], frontend_dir))

    results: list[CheckResult] = []
    for name, cmd, workdir in commands:
        t0 = time.monotonic()
        try:
            code, out = _run_cmd(cmd, cwd=workdir)
        except subprocess.TimeoutExpired:
            results.append(
                CheckResult(
                    name=name,
                    command=cmd,
                    ok=False,
                    duration_seconds=time.monotonic() - t0,
                    output_tail=f"Timed out after {LOCAL_CMD_TIMEOUT_SECONDS}s",
                )
            )
            return False, results
        dt = time.monotonic() - t0
        ok = code == 0
        results.append(
            CheckResult(
                name=name,
                command=cmd,
                ok=ok,
                duration_seconds=dt,
                output_tail="" if ok else _tail_lines(out, 60),
            )
        )
        if not ok:
            return False, results
    return True, results


def push_head(branch: str, *, allow_dirty: bool = False, cwd: Path = REPO_ROOT) -> tuple[bool, str]:
    if not allow_dirty:
        code, out = _run_cmd(["git", "status", "--porcelain"], cwd=cwd, timeout=15)
        if code != 0:
            return False, f"git status failed: {out.strip()}"
        if out.strip():
            return False, "Working tree has uncommitted changes; commit them or pass --allow-dirty."
    code, out = _run_cmd(["git", "push", "origin", f"HEAD:refs/heads/{branch}"], cwd=cwd, timeout=120)
    if code != 0:
        return False, _tail_lines(out, 30)
    return True, out.strip()


def _extract_runs(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        runs = payload.get("workflow_runs")
        if isinstance(runs, list):
            return [r for r in runs if isinstance(r, dict)]
    return []


def _extract_jobs(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        jobs = payload.get("jobs")
        if isinstance(jobs, list):
            return [j for j in jobs if isinstance(j, dict)]
    return []


def _compact_run(run: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": run.get("id"),
        "name": run.get("name"),
        "status": run.get("status"),
        "conclusion": run.get("conclusion"),
        "event": run.get("event"),
        "head_sha": run.get("head_sha"),
        "html_url": run.get("html_url"),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
    }


def _find_matching_run(
    runs: list[dict[str, Any]],
    sha: str,
    *,
    preferred_event: str | None = None,
    min_created_at: str | None = None,
) -> dict[str, Any] | None:
    matches = [r for r in runs if r.get("head_sha") == sha]
    if min_created_at:
        newer = [
            r
            for r in matches
            if not (r.get("conclusion") == "skipped" and str(r.get("created_at") or "") < min_created_at)
        ]
        matches = newer
    if not matches:
        return None
    if preferred_event:
        preferred = [r for r in matches if r.get("event") == preferred_event]
        if preferred:
            matches = preferred
    # Newest run first (highest id).
    matches.sort(key=lambda r: int(r.get("id") or 0), reverse=True)
    return matches[0]


def _inspect_queue_ahead(runs: list[dict[str, Any]], my_run_id: int) -> dict[str, Any] | None:
    active_ahead = [
        {
            "id": r.get("id"),
            "status": r.get("status"),
            "head_sha": str(r.get("head_sha") or "")[:7],
            "html_url": r.get("html_url"),
        }
        for r in runs
        if int(r.get("id") or 0) < my_run_id and r.get("status") in ("in_progress", "queued", "waiting")
    ]
    if not active_ahead:
        return None
    return {"ahead_count": len(active_ahead), "ahead_runs": active_ahead[:5]}


def _fetch_failure_details(
    mcp: McpClient,
    owner: str,
    repo: str,
    run_id: int,
    *,
    include_coolify: bool = False,
) -> tuple[list[dict[str, Any]], str, str]:
    failed_jobs: list[dict[str, Any]] = []
    try:
        jobs_payload = mcp.call_tool(
            "github-actions_actions_list",
            {
                "method": "list_workflow_jobs",
                "owner": owner,
                "repo": repo,
                "resource_id": str(run_id),
                "perPage": 100,
            },
        )
        for job in _extract_jobs(jobs_payload):
            conclusion = job.get("conclusion")
            if conclusion in ("failure", "timed_out", "cancelled", "action_required"):
                failed_steps = [
                    s.get("name")
                    for s in (job.get("steps") or [])
                    if isinstance(s, dict) and s.get("conclusion") in ("failure", "timed_out", "cancelled")
                ]
                failed_jobs.append(
                    {
                        "id": job.get("id"),
                        "name": job.get("name"),
                        "conclusion": conclusion,
                        "failed_steps": failed_steps,
                        "html_url": job.get("html_url"),
                    }
                )
    except WatchError:
        pass

    log_tail = ""
    try:
        logs_payload = mcp.call_tool(
            "github-actions_get_job_logs",
            {
                "owner": owner,
                "repo": repo,
                "run_id": run_id,
                "failed_only": True,
                "return_content": True,
                "tail_lines": LOG_TAIL_LINES,
            },
        )
        if isinstance(logs_payload, str):
            log_tail = _tail_lines(logs_payload, LOG_TAIL_LINES)
        elif isinstance(logs_payload, dict):
            log_tail = _tail_lines(json.dumps(logs_payload, indent=2), LOG_TAIL_LINES)
    except WatchError as exc:
        log_tail = f"(could not fetch failed job logs: {exc})"

    coolify_hint = ""
    if include_coolify:
        try:
            deployments = mcp.call_tool(
                "coolify_list_deployments",
                {"status": "failed", "per_page": 5},
            )
            if isinstance(deployments, dict):
                items = deployments.get("data") or deployments.get("deployments") or []
            elif isinstance(deployments, list):
                items = deployments
            else:
                items = []
            if items:
                latest = items[0] if isinstance(items[0], dict) else {}
                dep_uuid = latest.get("deployment_uuid") or latest.get("uuid")
                dep_app = latest.get("application_name") or latest.get("application_id")
                coolify_hint = (
                    f"Latest failed Coolify deployment: uuid={dep_uuid} "
                    f"app={dep_app} status={latest.get('status')}"
                )
        except WatchError:
            pass

    return failed_jobs, log_tail, coolify_hint


def _poll_with_retry(fn: Any, *, sleep_fn: Any = time.sleep) -> Any:
    consecutive = 0
    while True:
        try:
            return fn()
        except WatchError:
            consecutive += 1
            if consecutive >= MAX_CONSECUTIVE_POLL_ERRORS:
                raise
            sleep_fn(min(5 * consecutive, 30))


def watch_ci_and_deploy(
    mcp: McpClient,
    *,
    owner: str,
    repo: str,
    branch: str,
    sha: str,
    ci_workflow: str = "ci.yml",
    deploy_workflow: str = "deploy.yml",
    skip_deploy: bool = False,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    poll_interval_seconds: int = DEFAULT_POLL_INTERVAL_SECONDS,
    appear_timeout_seconds: int = DEFAULT_APPEAR_TIMEOUT_SECONDS,
    monotonic_fn: Any = time.monotonic,
    sleep_fn: Any = time.sleep,
) -> WatchSummary:
    started = monotonic_fn()
    deadline = started + timeout_seconds
    summary = WatchSummary(ok=False, status="failed", sha=sha, branch=branch, owner=owner, repo=repo)

    # Phase 1: Locate and watch CI run for `sha`.
    ci_appear_deadline = min(deadline, started + appear_timeout_seconds)
    ci_run: dict[str, Any] | None = None
    while monotonic_fn() < ci_appear_deadline:
        payload = _poll_with_retry(
            lambda: mcp.call_tool(
                "github-actions_actions_list",
                {
                    "method": "list_workflow_runs",
                    "owner": owner,
                    "repo": repo,
                    "resource_id": ci_workflow,
                    "workflow_runs_filter": {"branch": branch},
                    "perPage": 20,
                },
            ),
            sleep_fn=sleep_fn,
        )
        ci_run = _find_matching_run(_extract_runs(payload), sha)
        if ci_run:
            break
        sleep_fn(min(poll_interval_seconds, max(1.0, ci_appear_deadline - monotonic_fn())))

    if not ci_run:
        summary.status = "timeout"
        summary.failure_stage = "ci_discovery"
        summary.failure_reason = (
            f"No {ci_workflow} run found for {sha[:7]} on {branch} within {appear_timeout_seconds}s."
        )
        summary.elapsed_seconds = monotonic_fn() - started
        return summary

    ci_run_id = int(ci_run["id"])
    while True:
        summary.ci_run = _compact_run(ci_run)
        if ci_run.get("status") == "completed":
            break
        if monotonic_fn() >= deadline:
            summary.status = "timeout"
            summary.failure_stage = "ci"
            summary.failure_reason = (
                f"Timed out after {timeout_seconds}s waiting for CI run {ci_run_id} "
                f"(status={ci_run.get('status')})."
            )
            summary.elapsed_seconds = monotonic_fn() - started
            return summary
        sleep_fn(min(poll_interval_seconds, max(1.0, deadline - monotonic_fn())))
        ci_run = _poll_with_retry(
            lambda: mcp.call_tool(
                "github-actions_actions_get",
                {
                    "method": "get_workflow_run",
                    "owner": owner,
                    "repo": repo,
                    "resource_id": str(ci_run_id),
                },
            ),
            sleep_fn=sleep_fn,
        )

    ci_conclusion = ci_run.get("conclusion")
    if ci_conclusion != "success":
        summary.status = "failed"
        summary.failure_stage = "ci"
        reason = f"CI run {ci_run_id} finished with conclusion={ci_conclusion}."
        if ci_conclusion == "cancelled":
            reason += " (Likely superseded by a newer push to main due to CI cancel-in-progress.)"
        summary.failure_reason = reason
        failed_jobs, log_tail, _ = _fetch_failure_details(mcp, owner, repo, ci_run_id, include_coolify=False)
        summary.failed_jobs = failed_jobs
        summary.log_tail = log_tail
        summary.elapsed_seconds = monotonic_fn() - started
        return summary

    if skip_deploy:
        summary.ok = True
        summary.status = "success"
        summary.elapsed_seconds = monotonic_fn() - started
        return summary

    # Phase 2: Locate and watch Deploy (Staging) run triggered by CI for `sha`.
    deploy_appear_deadline = min(deadline, monotonic_fn() + appear_timeout_seconds)
    deploy_run: dict[str, Any] | None = None
    deploy_runs_snapshot: list[dict[str, Any]] = []
    while monotonic_fn() < deploy_appear_deadline:
        payload = _poll_with_retry(
            lambda: mcp.call_tool(
                "github-actions_actions_list",
                {
                    "method": "list_workflow_runs",
                    "owner": owner,
                    "repo": repo,
                    "resource_id": deploy_workflow,
                    "perPage": 20,
                },
            ),
            sleep_fn=sleep_fn,
        )
        deploy_runs_snapshot = _extract_runs(payload)
        deploy_run = _find_matching_run(
            deploy_runs_snapshot,
            sha,
            preferred_event="workflow_run",
            min_created_at=str(ci_run.get("updated_at") or "") or None,
        )
        if deploy_run:
            break
        sleep_fn(min(poll_interval_seconds, max(1.0, deploy_appear_deadline - monotonic_fn())))

    if not deploy_run:
        summary.status = "timeout"
        summary.failure_stage = "deploy_discovery"
        summary.failure_reason = (
            f"CI succeeded (run {ci_run_id}), but no {deploy_workflow} run appeared for {sha[:7]} "
            f"within {appear_timeout_seconds}s."
        )
        summary.elapsed_seconds = monotonic_fn() - started
        return summary

    deploy_run_id = int(deploy_run["id"])
    while True:
        summary.deploy_run = _compact_run(deploy_run)
        status = deploy_run.get("status")
        if status == "completed":
            break
        if monotonic_fn() >= deadline:
            # Surface queue contention clearly if still queued/waiting.
            if status in ("queued", "waiting"):
                try:
                    latest_list = mcp.call_tool(
                        "github-actions_actions_list",
                        {
                            "method": "list_workflow_runs",
                            "owner": owner,
                            "repo": repo,
                            "resource_id": deploy_workflow,
                            "perPage": 20,
                        },
                    )
                    summary.queue_info = _inspect_queue_ahead(_extract_runs(latest_list), deploy_run_id)
                except WatchError:
                    summary.queue_info = _inspect_queue_ahead(deploy_runs_snapshot, deploy_run_id)
            summary.status = "timeout"
            summary.failure_stage = "deploy"
            summary.failure_reason = (
                f"Timed out after {timeout_seconds}s waiting for Deploy run {deploy_run_id} "
                f"(status={status})."
            )
            summary.elapsed_seconds = monotonic_fn() - started
            return summary
        sleep_fn(min(poll_interval_seconds, max(1.0, deadline - monotonic_fn())))
        deploy_run = _poll_with_retry(
            lambda: mcp.call_tool(
                "github-actions_actions_get",
                {
                    "method": "get_workflow_run",
                    "owner": owner,
                    "repo": repo,
                    "resource_id": str(deploy_run_id),
                },
            ),
            sleep_fn=sleep_fn,
        )

    deploy_conclusion = deploy_run.get("conclusion")
    if deploy_conclusion != "success":
        summary.status = "failed"
        summary.failure_stage = "deploy"
        summary.failure_reason = f"Deploy run {deploy_run_id} finished with conclusion={deploy_conclusion}."
        failed_jobs, log_tail, coolify_hint = _fetch_failure_details(
            mcp, owner, repo, deploy_run_id, include_coolify=True
        )
        summary.failed_jobs = failed_jobs
        summary.log_tail = log_tail
        summary.coolify_hint = coolify_hint
        summary.elapsed_seconds = monotonic_fn() - started
        return summary

    summary.ok = True
    summary.status = "success"
    summary.elapsed_seconds = monotonic_fn() - started
    return summary


def format_report(summary: WatchSummary) -> str:
    lines: list[str] = []
    short_sha = summary.sha[:7]
    if summary.ok:
        lines.append(
            f"OK [{short_sha}] {summary.owner}/{summary.repo}@{summary.branch} "
            f"({summary.elapsed_seconds:.0f}s)"
        )
    else:
        lines.append(
            f"{summary.status.upper()} [{short_sha}] stage={summary.failure_stage} "
            f"({summary.elapsed_seconds:.0f}s): {summary.failure_reason}"
        )

    if summary.local_checks:
        passed = sum(1 for c in summary.local_checks if c.ok)
        lines.append(f"Local checks: {passed}/{len(summary.local_checks)} passed")
        for c in summary.local_checks:
            if not c.ok:
                lines.append(f"  FAILED {c.name} ({c.duration_seconds:.1f}s): {' '.join(c.command)}")
                if c.output_tail:
                    lines.append("--- local check output tail ---")
                    lines.append(c.output_tail)

    if summary.ci_run:
        lines.append(
            f"CI:     run={summary.ci_run.get('id')} status={summary.ci_run.get('status')} "
            f"conclusion={summary.ci_run.get('conclusion')} {summary.ci_run.get('html_url') or ''}".rstrip()
        )
    if summary.deploy_run:
        dep_url = summary.deploy_run.get("html_url") or ""
        lines.append(
            f"Deploy: run={summary.deploy_run.get('id')} status={summary.deploy_run.get('status')} "
            f"conclusion={summary.deploy_run.get('conclusion')} {dep_url}".rstrip()
        )

    if summary.queue_info:
        ahead = summary.queue_info.get("ahead_runs") or []
        ahead_desc = ", ".join(f"{r['id']}({r['head_sha']}:{r['status']})" for r in ahead)
        lines.append(f"Queue:  {summary.queue_info.get('ahead_count')} run(s) ahead: {ahead_desc}")

    if summary.failed_jobs:
        lines.append("Failed jobs:")
        for job in summary.failed_jobs:
            steps = ", ".join(job.get("failed_steps") or [])
            suffix = f" [steps: {steps}]" if steps else ""
            lines.append(f"  - {job.get('name')} ({job.get('conclusion')}){suffix}")

    if summary.coolify_hint:
        lines.append(summary.coolify_hint)

    if summary.log_tail:
        lines.append("--- failed job log tail ---")
        lines.append(summary.log_tail)

    if summary.status == "timeout":
        lines.append(
            f"Resume: python3 scripts/ship_and_watch.py --watch-only "
            f"--sha {summary.sha} --branch {summary.branch}"
        )

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run local pre-push checks and silently watch GitHub CI + Staging Deploy via MCP."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local-only", action="store_true", help="Run local pre-push checks only.")
    mode.add_argument(
        "--watch-only", action="store_true", help="Skip local checks/push and watch CI + Deploy."
    )
    parser.add_argument(
        "--push",
        action="store_true",
        help="Push HEAD to origin/<branch> after local checks pass (never force-pushes).",
    )
    parser.add_argument(
        "--allow-dirty", action="store_true", help="Allow --push even with uncommitted files."
    )
    parser.add_argument("--branch", default="main", help="Target branch (default: main).")
    parser.add_argument("--sha", default="", help="Commit SHA to watch (default: git rev-parse HEAD).")
    parser.add_argument("--owner", default="", help="GitHub repo owner (default: inferred from origin).")
    parser.add_argument("--repo", default="", help="GitHub repo name (default: inferred from origin).")
    parser.add_argument("--ci-workflow", default="ci.yml", help="CI workflow filename (default: ci.yml).")
    parser.add_argument(
        "--deploy-workflow", default="deploy.yml", help="Deploy workflow filename (default: deploy.yml)."
    )
    parser.add_argument(
        "--skip-deploy", action="store_true", help="Stop after CI succeeds; do not wait for Deploy."
    )
    parser.add_argument("--skip-tests", action="store_true", help="Skip local pytest during pre-push checks.")
    parser.add_argument("--skip-frontend", action="store_true", help="Skip local frontend checks.")
    parser.add_argument(
        "--pytest",
        nargs="+",
        default=None,
        help="Explicit pytest paths/args to run during the local pre-push gate.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Total watch timeout in seconds (default: {DEFAULT_TIMEOUT_SECONDS}).",
    )
    parser.add_argument(
        "--poll-interval",
        type=int,
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        help=f"Polling interval in seconds (default: {DEFAULT_POLL_INTERVAL_SECONDS}).",
    )
    parser.add_argument(
        "--appear-timeout",
        type=int,
        default=DEFAULT_APPEAR_TIMEOUT_SECONDS,
        help=f"Seconds to wait for a workflow run to appear (default: {DEFAULT_APPEAR_TIMEOUT_SECONDS}).",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON summary on stdout.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    owner, repo = detect_repo_owner_name()
    if args.owner:
        owner = args.owner
    if args.repo:
        repo = args.repo
    if not (owner and repo) and not args.local_only:
        print("Cannot identify the GitHub repository; supply --owner and --repo.", file=sys.stderr)
        return 1
    sha = args.sha.strip() or detect_head_sha()

    t0 = time.monotonic()
    local_results: list[CheckResult] = []

    if not args.watch_only:
        ok, local_results = run_local_checks(
            branch=args.branch,
            pytest_args=args.pytest,
            skip_tests=args.skip_tests,
            skip_frontend=args.skip_frontend,
        )
        if not ok:
            failed = local_results[-1]
            summary = WatchSummary(
                ok=False,
                status="failed",
                sha=sha,
                branch=args.branch,
                owner=owner,
                repo=repo,
                local_checks=local_results,
                failure_stage="local",
                failure_reason=f"Local check '{failed.name}' failed.",
                elapsed_seconds=time.monotonic() - t0,
            )
            print(json.dumps(summary.to_dict(), indent=2) if args.json else format_report(summary))
            return 1

        if args.local_only:
            summary = WatchSummary(
                ok=True,
                status="success",
                sha=sha,
                branch=args.branch,
                owner=owner,
                repo=repo,
                local_checks=local_results,
                elapsed_seconds=time.monotonic() - t0,
            )
            print(json.dumps(summary.to_dict(), indent=2) if args.json else format_report(summary))
            return 0

        if args.push:
            pushed, push_msg = push_head(args.branch, allow_dirty=args.allow_dirty)
            if not pushed:
                summary = WatchSummary(
                    ok=False,
                    status="failed",
                    sha=sha,
                    branch=args.branch,
                    owner=owner,
                    repo=repo,
                    local_checks=local_results,
                    failure_stage="push",
                    failure_reason=push_msg,
                    elapsed_seconds=time.monotonic() - t0,
                )
                print(json.dumps(summary.to_dict(), indent=2) if args.json else format_report(summary))
                return 1

    try:
        with McpClient() as mcp:
            summary = watch_ci_and_deploy(
                mcp,
                owner=owner,
                repo=repo,
                branch=args.branch,
                sha=sha,
                ci_workflow=args.ci_workflow,
                deploy_workflow=args.deploy_workflow,
                skip_deploy=args.skip_deploy,
                timeout_seconds=args.timeout,
                poll_interval_seconds=args.poll_interval,
                appear_timeout_seconds=args.appear_timeout,
            )
    except WatchError as exc:
        summary = WatchSummary(
            ok=False,
            status="failed",
            sha=sha,
            branch=args.branch,
            owner=owner,
            repo=repo,
            local_checks=local_results,
            failure_stage="watch",
            failure_reason=str(exc),
            elapsed_seconds=time.monotonic() - t0,
        )
        print(json.dumps(summary.to_dict(), indent=2) if args.json else format_report(summary))
        return 1

    summary.local_checks = local_results
    summary.elapsed_seconds = time.monotonic() - t0
    print(json.dumps(summary.to_dict(), indent=2) if args.json else format_report(summary))
    if summary.ok:
        return 0
    return 2 if summary.status == "timeout" else 1


if __name__ == "__main__":
    raise SystemExit(main())

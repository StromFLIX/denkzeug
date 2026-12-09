"""Unit tests for scripts/ship_and_watch.py."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ship_and_watch as sw


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeMcp:
    def __init__(self, responses: list[tuple[str, Any]]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        assert self.responses, f"Unexpected MCP call: {name} {arguments}"
        expected_name, payload = self.responses.pop(0)
        assert name == expected_name, f"Expected tool {expected_name}, got {name}"
        if isinstance(payload, Exception):
            raise payload
        return payload


def test_parse_sse_and_json_responses() -> None:
    json_body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})
    assert sw.McpClient._parse_response_body(json_body) == {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"ok": True},
    }

    sse_body = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"hello"}]}}\n\n'
    )
    parsed = sw.McpClient._parse_response_body(sse_body)
    assert parsed["result"]["content"][0]["text"] == "hello"


def test_null_mcp_targets_leaves_discovery_unfiltered(monkeypatch) -> None:
    monkeypatch.setenv("NAUTIONETTE_MCP_TARGETS_JSON", "null")
    assert sw.McpClient().targets is None


def test_watch_ci_and_deploy_happy_path_with_queue_wait() -> None:
    sha = "a" * 40
    clock = FakeClock()
    mcp = FakeMcp(
        [
            # CI discovery: first empty, then found in_progress
            ("github-actions_actions_list", {"workflow_runs": []}),
            (
                "github-actions_actions_list",
                {
                    "workflow_runs": [
                        {
                            "id": 101,
                            "name": "CI",
                            "head_sha": sha,
                            "status": "in_progress",
                            "conclusion": None,
                            "html_url": "https://github.com/o/r/actions/runs/101",
                        }
                    ]
                },
            ),
            # CI poll -> completed success
            (
                "github-actions_actions_get",
                {
                    "id": 101,
                    "name": "CI",
                    "head_sha": sha,
                    "status": "completed",
                    "conclusion": "success",
                    "html_url": "https://github.com/o/r/actions/runs/101",
                },
            ),
            # Deploy discovery -> queued behind another run
            (
                "github-actions_actions_list",
                {
                    "workflow_runs": [
                        {
                            "id": 202,
                            "name": "Deploy",
                            "event": "workflow_run",
                            "head_sha": sha,
                            "status": "queued",
                            "conclusion": None,
                            "html_url": "https://github.com/o/r/actions/runs/202",
                        },
                        {
                            "id": 201,
                            "name": "Deploy",
                            "event": "workflow_run",
                            "head_sha": "b" * 40,
                            "status": "in_progress",
                            "conclusion": None,
                        },
                    ]
                },
            ),
            # Deploy poll -> in_progress -> completed success
            (
                "github-actions_actions_get",
                {
                    "id": 202,
                    "name": "Deploy",
                    "event": "workflow_run",
                    "head_sha": sha,
                    "status": "in_progress",
                    "conclusion": None,
                    "html_url": "https://github.com/o/r/actions/runs/202",
                },
            ),
            (
                "github-actions_actions_get",
                {
                    "id": 202,
                    "name": "Deploy",
                    "event": "workflow_run",
                    "head_sha": sha,
                    "status": "completed",
                    "conclusion": "success",
                    "html_url": "https://github.com/o/r/actions/runs/202",
                },
            ),
        ]
    )

    summary = sw.watch_ci_and_deploy(
        mcp,  # type: ignore[arg-type]
        owner="StromFLIX",
        repo="denkzeug",
        branch="main",
        sha=sha,
        timeout_seconds=3600,
        poll_interval_seconds=25,
        appear_timeout_seconds=120,
        monotonic_fn=clock.monotonic,
        sleep_fn=clock.sleep,
    )

    assert summary.ok is True
    assert summary.status == "success"
    assert summary.ci_run is not None and summary.ci_run["id"] == 101
    assert summary.deploy_run is not None and summary.deploy_run["id"] == 202
    report = sw.format_report(summary)
    assert f"OK [{sha[:7]}]" in report
    assert "run=101" in report
    assert "run=202" in report


def test_watch_ci_failure_fetches_failed_jobs_and_logs() -> None:
    sha = "c" * 40
    clock = FakeClock()
    mcp = FakeMcp(
        [
            (
                "github-actions_actions_list",
                {
                    "workflow_runs": [
                        {
                            "id": 301,
                            "name": "CI",
                            "head_sha": sha,
                            "status": "completed",
                            "conclusion": "failure",
                            "html_url": "https://github.com/o/r/actions/runs/301",
                        }
                    ]
                },
            ),
            (
                "github-actions_actions_list",
                {
                    "jobs": [
                        {
                            "id": 9001,
                            "name": "Python",
                            "conclusion": "failure",
                            "steps": [
                                {"name": "Lint", "conclusion": "success"},
                                {"name": "Type check", "conclusion": "failure"},
                            ],
                            "html_url": "https://github.com/o/r/actions/runs/301/job/9001",
                        }
                    ]
                },
            ),
            ("github-actions_get_job_logs", "error[invalid-return-type]: foo.py:12"),
        ]
    )

    summary = sw.watch_ci_and_deploy(
        mcp,  # type: ignore[arg-type]
        owner="StromFLIX",
        repo="denkzeug",
        branch="main",
        sha=sha,
        monotonic_fn=clock.monotonic,
        sleep_fn=clock.sleep,
    )

    assert summary.ok is False
    assert summary.status == "failed"
    assert summary.failure_stage == "ci"
    assert len(summary.failed_jobs) == 1
    assert summary.failed_jobs[0]["failed_steps"] == ["Type check"]
    assert "invalid-return-type" in summary.log_tail
    report = sw.format_report(summary)
    assert "Python (failure) [steps: Type check]" in report


def test_watch_deploy_timeout_reports_queue_contention_and_resume_hint() -> None:
    sha = "d" * 40
    clock = FakeClock()
    mcp = FakeMcp(
        [
            (
                "github-actions_actions_list",
                {
                    "workflow_runs": [
                        {
                            "id": 401,
                            "name": "CI",
                            "head_sha": sha,
                            "status": "completed",
                            "conclusion": "success",
                        }
                    ]
                },
            ),
            (
                "github-actions_actions_list",
                {
                    "workflow_runs": [
                        {
                            "id": 502,
                            "name": "Deploy",
                            "event": "workflow_run",
                            "head_sha": sha,
                            "status": "queued",
                            "conclusion": None,
                        },
                        {
                            "id": 501,
                            "name": "Deploy",
                            "event": "workflow_run",
                            "head_sha": "e" * 40,
                            "status": "in_progress",
                            "conclusion": None,
                        },
                    ]
                },
            ),
            # Poll once -> still queued -> hits 30s timeout -> refreshes queue list
            (
                "github-actions_actions_get",
                {
                    "id": 502,
                    "name": "Deploy",
                    "event": "workflow_run",
                    "head_sha": sha,
                    "status": "queued",
                    "conclusion": None,
                },
            ),
            (
                "github-actions_actions_list",
                {
                    "workflow_runs": [
                        {
                            "id": 502,
                            "name": "Deploy",
                            "event": "workflow_run",
                            "head_sha": sha,
                            "status": "queued",
                        },
                        {
                            "id": 501,
                            "name": "Deploy",
                            "event": "workflow_run",
                            "head_sha": "e" * 40,
                            "status": "in_progress",
                        },
                    ]
                },
            ),
        ]
    )

    summary = sw.watch_ci_and_deploy(
        mcp,  # type: ignore[arg-type]
        owner="StromFLIX",
        repo="denkzeug",
        branch="main",
        sha=sha,
        timeout_seconds=30,
        poll_interval_seconds=30,
        appear_timeout_seconds=30,
        monotonic_fn=clock.monotonic,
        sleep_fn=clock.sleep,
    )

    assert summary.ok is False
    assert summary.status == "timeout"
    assert summary.failure_stage == "deploy"
    assert summary.queue_info is not None
    assert summary.queue_info["ahead_count"] == 1
    assert summary.queue_info["ahead_runs"][0]["id"] == 501
    report = sw.format_report(summary)
    assert "Queue:  1 run(s) ahead: 501(eeeeeee:in_progress)" in report
    assert f"--watch-only --sha {sha}" in report


def test_watch_retries_transient_poll_errors() -> None:
    sha = "f" * 40
    clock = FakeClock()
    mcp = FakeMcp(
        [
            ("github-actions_actions_list", sw.WatchError("transient 502")),
            (
                "github-actions_actions_list",
                {
                    "workflow_runs": [
                        {
                            "id": 601,
                            "name": "CI",
                            "head_sha": sha,
                            "status": "completed",
                            "conclusion": "success",
                        }
                    ]
                },
            ),
        ]
    )

    summary = sw.watch_ci_and_deploy(
        mcp,  # type: ignore[arg-type]
        owner="StromFLIX",
        repo="denkzeug",
        branch="main",
        sha=sha,
        skip_deploy=True,
        monotonic_fn=clock.monotonic,
        sleep_fn=clock.sleep,
    )

    assert summary.ok is True
    assert len(mcp.calls) == 2


def test_infer_pytest_targets_selects_changed_and_core_tests(tmp_path: Path) -> None:
    (tmp_path / "tests" / "backend").mkdir(parents=True)
    (tmp_path / "tests" / "backend" / "test_usage.py").write_text("", encoding="utf-8")
    (tmp_path / "tests" / "test_image_context.py").write_text("", encoding="utf-8")
    (tmp_path / "tests" / "test_ship_and_watch.py").write_text("", encoding="utf-8")

    targets = sw.infer_pytest_targets(
        ["services/backend/nautionette_backend/usage.py", "scripts/ship_and_watch.py"],
        cwd=tmp_path,
    )
    assert "tests/backend/test_usage.py" in targets
    assert "tests/test_ship_and_watch.py" in targets
    assert "tests/test_image_context.py" in targets


def test_default_timeout_is_generous() -> None:
    args = sw.build_parser().parse_args([])
    assert args.timeout >= 3600


@pytest.mark.parametrize("status", [400, 404])
def test_mcp_client_recovers_stale_session_once(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    client = sw.McpClient(url="http://example.invalid/mcp", targets=["github-actions"])
    client._connected = True
    client.session_id = "old-sid"

    calls: list[str] = []

    def fake_send(method: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append(method)
        if method == "tools/call" and len(calls) == 1:
            raise sw.McpHttpError(status, "stale session", "old-sid")
        if method == "initialize":
            client.session_id = "new-sid"
            return {}
        if method == "notifications/initialized":
            return {}
        return {"content": [{"type": "text", "text": '{"ok": true}'}]}

    monkeypatch.setattr(client, "_send", fake_send)
    result = client.call_tool("github-actions_actions_list", {})
    assert result == {"ok": True}
    assert calls == ["tools/call", "initialize", "notifications/initialized", "tools/call"]
    assert client.session_id == "new-sid"

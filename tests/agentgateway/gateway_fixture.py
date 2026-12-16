"""Start the real Denkzeug TypeScript gateway on an ephemeral local port for E2E tests."""

from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
GATEWAY_ENTRY = REPO_ROOT / "services/agentgateway/dist/index.js"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.contextmanager
def run_gateway(
    tmp_path: Path,
    *,
    env: dict[str, str] | None = None,
    workflow_mcp_url: str = "",
    mcp_targets: list[dict[str, Any]] | None = None,
    llm_models: list[dict[str, Any]] | None = None,
) -> Iterator[str]:
    """Run the compiled Denkzeug gateway and yield its http://127.0.0.1:<port> URL."""
    if not GATEWAY_ENTRY.exists():
        raise RuntimeError(
            f"Gateway bundle not built at {GATEWAY_ENTRY}. Run `npm run build` in services/agentgateway."
        )
    port = free_port()
    db_path = tmp_path / f"gateway-{port}.db"
    proc_env = {
        **os.environ,
        "GATEWAY_PORT": str(port),
        "GATEWAY_HEALTH_PORT": "0",
        "GATEWAY_DB_PATH": str(db_path),
        "GATEWAY_NO_BASELINE_TARGETS": "0" if workflow_mcp_url else "1",
        "WORKFLOW_MCP_URL": workflow_mcp_url,
        **(env or {}),
    }
    for secret_key in (
        "CLI_OAUTH_TOKEN",
        "INTERNAL_TOKEN",
        "GATEWAY_ADMIN_TOKEN",
        "GATEWAY_WORKER_TOKEN",
        "GATEWAY_TOKEN_SIGNING_KEY",
    ):
        if secret_key not in (env or {}):
            proc_env.pop(secret_key, None)

    node = shutil.which("node")
    if not node:
        raise RuntimeError("node executable is required to run the Denkzeug gateway")
    proc = subprocess.Popen(  # noqa: S603
        [node, str(GATEWAY_ENTRY)],
        cwd=str(REPO_ROOT / "services/agentgateway"),
        env=proc_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
                raise RuntimeError(f"Gateway exited early ({proc.returncode}): {err}")
            try:
                if httpx.get(f"{base_url}/healthz/ready", timeout=0.5).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        else:
            raise TimeoutError("Timed out waiting for Denkzeug gateway readiness")

        if mcp_targets:
            res = httpx.put(
                f"{base_url}/api/config/resources/mcp.target",
                json={"resources": [{"value": t} for t in mcp_targets]},
                timeout=10,
            )
            res.raise_for_status()
        if llm_models:
            res = httpx.put(
                f"{base_url}/api/config/resources/llm.model",
                json={"resources": [{"value": m} for m in llm_models]},
                timeout=10,
            )
            res.raise_for_status()

        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

"""The only door to Docker. Fixed verbs, nothing generic."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import httpx

from ..config import settings
from .http import internal_headers, shared


class BrokerClient:
    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or settings.broker_url).rstrip("/")

    async def health(self) -> dict[str, Any]:
        response = await shared().get(f"{self.base_url}/healthz", timeout=5)
        response.raise_for_status()
        return response.json()

    async def agent_sets(self) -> list[dict[str, Any]]:
        response = await shared().get(f"{self.base_url}/agent-sets", headers=internal_headers(), timeout=10)
        response.raise_for_status()
        return response.json().get("agent_sets", [])

    async def run_agent(
        self, job: dict[str, Any], timeout: float | None = 900
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream until exit; None disables only the read timeout for exempt chats."""
        async with shared().stream(
            "POST",
            f"{self.base_url}/agent/run",
            json=job,
            headers=internal_headers(),
            timeout=httpx.Timeout(timeout if timeout is not None else 900, connect=10, read=timeout),
        ) as response:
            if response.status_code >= 400:
                body = (await response.aread()).decode("utf-8", "replace")
                yield {
                    "type": "error",
                    "message": f"broker returned {response.status_code}: {body[:400]}",
                }
                return
            async for line in response.aiter_lines():
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    yield {"type": "log", "text": line}

    async def package_artifact_status(self, artifact_id: str) -> str:
        response = await shared().get(
            f"{self.base_url}/packages/{artifact_id}/artifact", headers=internal_headers(), timeout=10
        )
        response.raise_for_status()
        status = response.json().get("status")
        if status not in ("present", "missing", "ownership_mismatch"):
            raise ValueError("Invalid package artifact status")
        return str(status)

    async def install_package(
        self,
        installation_id: str,
        source: str,
        allow_scripts: bool,
        *,
        expected: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, str | bool | dict[str, Any]] = {
            "installation_id": installation_id,
            "source": source,
            "allow_scripts": allow_scripts,
        }
        if expected is not None:
            payload["expected"] = expected
        response = await shared().post(
            f"{self.base_url}/packages/install",
            headers=internal_headers(),
            json=payload,
            timeout=360,
        )
        response.raise_for_status()
        return response.json()

    async def install_artcraft(self, installation_id: str, release: dict[str, str]) -> dict[str, str]:
        response = await shared().post(
            f"{self.base_url}/artcraft/install",
            headers=internal_headers(),
            json={"installation_id": installation_id, "release": release},
            timeout=360,
        )
        response.raise_for_status()
        data = response.json()
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    async def cleanup_artcraft(
        self, keep_installation_ids: Sequence[str], *, only_ids: Sequence[str] | None = None
    ) -> dict[str, int]:
        payload = {"keep_installation_ids": list(keep_installation_ids)}
        if only_ids is not None:
            payload["only_installation_ids"] = list(only_ids)
        response = await shared().post(
            f"{self.base_url}/artcraft/cleanup",
            headers=internal_headers(),
            json=payload,
            timeout=120,
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            return {"removed": 0, "kept": 0, "in_use": 0, "failed": 0, "total_after": 0}
        return {key: int(data.get(key, 0)) for key in ("removed", "kept", "in_use", "failed", "total_after")}

    async def restart_worker(self) -> dict[str, Any]:
        response = await shared().post(
            f"{self.base_url}/worker/restart", headers=internal_headers(), timeout=120
        )
        response.raise_for_status()
        return response.json()

    async def chat_agents(self, chat_id: str = "") -> list[dict[str, str]]:
        response = await shared().get(
            f"{self.base_url}/agent/chats",
            headers=internal_headers(),
            params={"chat_id": chat_id},
            timeout=10,
        )
        response.raise_for_status()
        raw_agents = response.json()["agents"]
        return [{str(k): str(v) for k, v in item.items()} for item in raw_agents]

    async def cleanup_chat_agent(self, chat_id: str, turn_id: str) -> None:
        response = await shared().post(
            f"{self.base_url}/agent/cleanup",
            headers=internal_headers(),
            json={"chat_id": chat_id, "turn_id": turn_id},
            timeout=90,
        )
        response.raise_for_status()
        if response.json().get("ok") is not True:
            raise RuntimeError("Old chat agent cleanup was not confirmed")

    async def refresh_project_credentials(
        self, chat_id: str, turn_id: str, credentials: Sequence[Mapping[str, Any]]
    ) -> bool:
        response = await shared().post(
            f"{self.base_url}/agent/project-credentials",
            headers=internal_headers(),
            json={"chat_id": chat_id, "turn_id": turn_id, "credentials": credentials},
            timeout=30,
        )
        response.raise_for_status()
        return response.json().get("ok") is True

    async def control_agent(self, chat_id: str, turn_id: str, command: dict[str, Any]) -> bool:
        response = await shared().post(
            f"{self.base_url}/agent/control",
            headers=internal_headers(),
            json={"chat_id": chat_id, "turn_id": turn_id, "command": command},
            timeout=10,
        )
        response.raise_for_status()
        return response.json().get("ok") is True


broker = BrokerClient()

"""agentgateway: the model routes, the MCP federation, and its own config store."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any, NotRequired, TypedDict
from urllib.parse import quote

import httpx

from .. import gateway_auth
from ..config import settings
from ..reasoning import ReasoningEffort
from .http import shared, upstream_problem


def _provider_name(provider: Any) -> str:
    """A model's provider is a name, a reference to one, or an inline definition."""
    if isinstance(provider, str):
        return provider
    if isinstance(provider, dict) and provider:
        return str(provider.get("reference") or next(iter(provider)))
    return ""


def _strip_userinfo(url: str) -> str:
    """A host may carry credentials; the picker only ever needs the address."""
    if "@" not in url or "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    return f"{scheme}://{rest.rsplit('@', 1)[1]}"


class PublicMcpTarget(TypedDict):
    name: str
    host: str
    transport: NotRequired[str]
    command: NotRequired[str]
    args: NotRequired[list[str]]
    env: NotRequired[dict[str, None]]
    selection_scoped: NotRequired[bool]
    cli_stdio_tools: NotRequired[list[str]]


class GatewayMcpHealth(TypedDict):
    status: str
    tool_count: NotRequired[int]
    scope: NotRequired[str]


class GatewayMcpSelectionHealth(TypedDict):
    status: str
    managed_targets: NotRequired[int]
    scoped_targets: NotRequired[int]


class GatewayHealth(TypedDict):
    status: str
    code: int
    mcp: GatewayMcpHealth
    mcp_selection: NotRequired[GatewayMcpSelectionHealth]


class GatewayConfig(TypedDict):
    mcp_prefix_mode: str
    providers: list[str]
    wildcard_models: bool
    model_routes: list[dict[str, str]]
    targets: list[PublicMcpTarget]


class ModelTestResult(TypedDict):
    ok: bool
    status: int | None
    model: NotRequired[str]
    message: str


def public_target(entry: dict[str, Any]) -> PublicMcpTarget:
    """Expose editable launch metadata, but never environment values or HTTP auth."""
    out: PublicMcpTarget
    if "stdio" in entry:
        stdio = entry["stdio"]
        out = {
            "name": entry.get("name") or "mcp",
            "host": "",
            "transport": "stdio",
            "command": stdio.get("cmd", ""),
            "args": stdio.get("args", []),
            "env": {key: None for key in stdio.get("env", {})},
        }
    else:
        out = {
            "name": entry.get("name") or "mcp",
            "host": _strip_userinfo(entry.get("mcp", {}).get("host", "")),
        }
    reviewed = entry.get("cliStdioTools")
    if isinstance(reviewed, list) and all(isinstance(item, str) for item in reviewed):
        out["cli_stdio_tools"] = reviewed
    out["selection_scoped"] = True
    return out


def _rpc(request_id: int | None, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if request_id is not None:
        message["id"] = request_id
    return message


def _rpc_result(response: httpx.Response) -> dict[str, Any]:
    """Streamable HTTP answers either as JSON or as a one-frame SSE body."""

    def result(payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict) or not isinstance(payload.get("result", {}), dict):
            raise ValueError("Invalid MCP response")
        if "error" in payload:
            raise ValueError("MCP request failed")
        return payload.get("result", {})

    text = response.text
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        for line in text.splitlines():
            if line.startswith("data:"):
                payload = json.loads(line[5:].strip())
                parsed = result(payload)
                if "result" in payload:
                    return parsed
        return {}
    return result(json.loads(text))


class MCPHTTPError(httpx.HTTPStatusError):
    """Safe handshake stage/reason, never provider text or credentials."""

    def __init__(self, response: httpx.Response, stage: str):
        self.stage = stage
        self.reason = "unclassified"
        self.rpc_code = None
        if len(response.content) <= 65536:
            try:
                payload = response.json()
                error = payload.get("error", {}) if isinstance(payload, dict) else {}
                message = error.get("message", "") if isinstance(error, dict) else ""
                code = error.get("code") if isinstance(error, dict) else None
                if type(code) is int and -(2**31) <= code < 2**31:
                    self.rpc_code = code
            except ValueError:
                message = response.text
            if isinstance(message, str):
                for needle, reason in (
                    ("session header is required", "missing_session_header"),
                    ("session ID is required", "missing_session_id"),
                    ("invalid session ID", "invalid_session_id"),
                    ("protocol version header/body mismatch", "protocol_mismatch"),
                    ("unsupported MCP protocol version", "unsupported_protocol"),
                    ("invalid MCP protocol version", "invalid_protocol"),
                    ("header/body mismatch", "header_mismatch"),
                    ("fail to deserialize request body", "invalid_request"),
                    ("invalid request parameters", "invalid_request"),
                    ("unknown resource", "authorization_denied"),
                    ("authorization denied", "authorization_denied"),
                ):
                    if needle in message:
                        self.reason = reason
                        break
        super().__init__(
            f"MCP {stage} failed (HTTP {response.status_code}, {self.reason})",
            request=response.request,
            response=response,
        )


def _mcp_status(response: httpx.Response, stage: str) -> None:
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError:
        raise MCPHTTPError(response, stage) from None


class GatewayClient:
    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or settings.gateway_admin_url).rstrip("/")

    def _auth_headers(self) -> dict[str, str]:
        return gateway_auth.admin_headers()

    async def revoke_agent_token(self, jti: str, exp: int) -> None:
        """Best-effort immediate revocation when an agent turn is stopped."""
        with contextlib.suppress(httpx.HTTPError, TimeoutError, RuntimeError):
            await shared().post(
                f"{self.base_url}/internal/tokens/revoke",
                json={"jti": jti, "exp": exp},
                headers=self._auth_headers(),
                timeout=3,
            )

    async def health(self) -> GatewayHealth:
        # Models can be healthy while the shared MCP handshake is completely
        # broken. Probe discovery too, without invoking any business tool.
        response = await shared().get(f"{self.base_url}/v1/models", headers=self._auth_headers(), timeout=5)
        result: GatewayHealth = {
            "status": "ok" if response.status_code < 400 else "degraded",
            "code": response.status_code,
            "mcp": {"status": "unavailable"},
        }
        try:
            from ..mcp_selection import target_headers

            async with asyncio.timeout(5):
                # Core health must not start package launchers. Optional MCP
                # integrations have isolated probes in Settings.
                url = f"{self.base_url}/mcp"
                tools = await self.mcp_tools(url, extra=target_headers([]), timeout=5)
                names = {tool["name"] for tool in tools}
                if not ("backend_system_status" in names and "workflows_list_workflows" in names):
                    raise ValueError("First-party MCP tools unavailable")
            result["mcp"] = {"status": "ok", "tool_count": len(tools), "scope": "first_party"}
        except (httpx.HTTPError, ValueError, TimeoutError):
            # Provider/transport errors can contain credentials. Health exposes
            # only availability; never exception text, URLs or response bodies.
            result["status"] = "degraded"
            result["mcp"] = {"status": "unavailable"}
        if result["mcp"]["status"] == "ok":
            try:
                async with asyncio.timeout(5):
                    resources = await self.config_resources("mcp.target")
                owned = [
                    item["value"] for item in resources if item.get("id") == item.get("value", {}).get("name")
                ]
                result["mcp_selection"] = {
                    "status": "ok",
                    "managed_targets": len(owned),
                    "scoped_targets": len(owned),
                }
            except (httpx.HTTPError, ValueError, TypeError, TimeoutError):
                result["mcp_selection"] = {"status": "unknown"}
        return result

    async def config(self) -> GatewayConfig:
        """The gateway's own view of itself: which upstream, which MCP targets.

        Only the naming is taken. Anything that could carry a key stays here.
        """
        # The effective view includes resources layered in through hybrid
        # storage; /api/config contains only the file-owned baseline.
        response = await shared().get(
            f"{self.base_url}/api/config/effective", headers=self._auth_headers(), timeout=10
        )
        response.raise_for_status()
        payload = response.json()
        providers: list[str] = []
        wildcard = False
        model_routes: list[dict[str, str]] = []
        for entry in (payload.get("llm") or {}).get("models", []) or []:
            provider = _provider_name(entry.get("provider"))
            if provider:
                if provider not in providers:
                    providers.append(provider)
                if isinstance(entry.get("name"), str):
                    route = {"name": entry["name"], "provider": provider}
                    if isinstance(entry.get("id"), str):
                        route["id"] = entry["id"]
                    model_routes.append(route)
            if entry.get("name") == "*":
                wildcard = True
        mcp = payload.get("mcp") or {}
        targets = [public_target(entry) for entry in mcp.get("targets", []) or []]
        return {
            "mcp_prefix_mode": mcp.get("prefixMode", "conditional"),
            "providers": providers,
            "wildcard_models": wildcard,
            "model_routes": model_routes,
            "targets": targets,
        }

    async def cli_oauth(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Private, fixed-origin CLI supervisor. Browser callback fields stay in POST bodies."""
        token = gateway_auth.cli_oauth_token() or settings.app_token
        if not token:
            raise ValueError("CLI OAuth requires configured authentication")
        # This credential belongs only to a private control service. Never send
        # it through an ambient proxy or follow a redirect to another origin.
        async with httpx.AsyncClient(trust_env=False, timeout=20, follow_redirects=False) as client:
            response = await client.request(
                method,
                f"{settings.gateway_cli_oauth_url}{path}",
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
        response.raise_for_status()
        value = response.json()
        if not isinstance(value, dict):
            raise ValueError("Invalid CLI supervisor response")
        return value

    async def runtime(self) -> dict[str, Any]:
        response = await shared().get(
            f"{self.base_url}/api/runtime", headers=self._auth_headers(), timeout=10
        )
        response.raise_for_status()
        return response.json()

    async def config_resources(self, kind: str) -> list[dict[str, Any]]:
        response = await shared().get(
            f"{self.base_url}/api/config/resources/{kind}", headers=self._auth_headers(), timeout=10
        )
        response.raise_for_status()
        # Agentgateway v1.8+ also lists read-only file-owned resources on this
        # endpoint; callers here manage database-owned hybrid records only.
        return [item for item in response.json().get("resources", []) if item.get("source") != "file"]

    async def put_config_resources(self, kind: str, values: list[dict[str, Any]]) -> list[dict[str, Any]]:
        response = await shared().put(
            f"{self.base_url}/api/config/resources/{kind}",
            json={"resources": [{"value": value} for value in values]},
            headers=self._auth_headers(),
            timeout=20,
        )
        response.raise_for_status()
        return response.json().get("resources", [])

    async def delete_config_resource(self, kind: str, resource_id: str) -> None:
        encoded = quote(resource_id, safe="")
        response = await shared().delete(
            f"{self.base_url}/api/config/resources/{kind}/{encoded}",
            headers=self._auth_headers(),
            timeout=20,
        )
        response.raise_for_status()

    async def integration_models(self, instance: str) -> dict[str, Any]:
        """Read a provider's own model list through the route configured for it."""
        encoded = quote(instance, safe="")
        response = await shared().get(
            f"{self.base_url}/_nautionette/integrations/{encoded}/models",
            headers=self._auth_headers(),
            timeout=20,
        )
        response.raise_for_status()
        return response.json()

    async def providers(self) -> list[dict[str, Any]]:
        """Built-in pi-ai providers exposed by Denkzeug's native gateway."""
        response = await shared().get(
            f"{self.base_url}/api/providers", headers=self._auth_headers(), timeout=10
        )
        if response.status_code == 404:
            return []
        response.raise_for_status()
        data = response.json().get("providers")
        return data if isinstance(data, list) else []

    async def provider_models(self, provider_id: str) -> dict[str, Any]:
        """Built-in model catalog for a pi-ai provider from Denkzeug's native gateway."""
        encoded = quote(provider_id, safe="")
        response = await shared().get(
            f"{self.base_url}/api/providers/{encoded}/models",
            headers=self._auth_headers(),
            timeout=15,
        )
        response.raise_for_status()
        return response.json()

    async def oauth_start(self, provider_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        encoded = quote(provider_id, safe="")
        response = await shared().post(
            f"{self.base_url}/api/providers/{encoded}/oauth/start",
            json=payload or {},
            headers=self._auth_headers(),
            timeout=20,
        )
        response.raise_for_status()
        return response.json()

    async def oauth_poll(self, provider_id: str, identifier: str) -> dict[str, Any]:
        p = quote(provider_id, safe="")
        i = quote(identifier, safe="")
        response = await shared().get(
            f"{self.base_url}/api/providers/{p}/oauth/login/{i}",
            headers=self._auth_headers(),
            timeout=20,
        )
        response.raise_for_status()
        return response.json()

    async def oauth_input(self, provider_id: str, identifier: str, value: str) -> dict[str, Any]:
        p = quote(provider_id, safe="")
        i = quote(identifier, safe="")
        response = await shared().post(
            f"{self.base_url}/api/providers/{p}/oauth/login/{i}/input",
            json={"value": value},
            headers=self._auth_headers(),
            timeout=20,
        )
        response.raise_for_status()
        return response.json()

    async def oauth_cancel(self, provider_id: str, identifier: str) -> None:
        p = quote(provider_id, safe="")
        i = quote(identifier, safe="")
        response = await shared().delete(
            f"{self.base_url}/api/providers/{p}/oauth/login/{i}",
            headers=self._auth_headers(),
            timeout=20,
        )
        if response.status_code != 404:
            response.raise_for_status()

    async def oauth_delete_credential(self, provider_id: str) -> None:
        p = quote(provider_id, safe="")
        response = await shared().delete(
            f"{self.base_url}/api/providers/{p}/oauth/credential",
            headers=self._auth_headers(),
            timeout=20,
        )
        if response.status_code != 404:
            response.raise_for_status()

    async def test_model(self, model: str, name: str, credential: str) -> ModelTestResult:
        """Make one small generation to prove an integration's auth and routing."""
        use_responses = model.startswith("copilot/")
        endpoint = "responses" if use_responses else "chat/completions"
        request = {
            "model": model,
            "stream": False,
            **(
                {"input": "Reply with OK.", "max_output_tokens": 32}
                if use_responses
                else {
                    "messages": [{"role": "user", "content": "Reply with OK."}],
                    "max_tokens": 32,
                }
            ),
        }
        response = await shared().post(
            f"{self.base_url}/v1/{endpoint}",
            json=request,
            headers=self._auth_headers(),
            timeout=90,
        )
        if response.status_code < 400:
            payload = response.json()
            return {
                "ok": True,
                "status": response.status_code,
                "model": payload.get("model") or model,
                "message": f"{name} answered through agentgateway.",
            }
        return {
            "ok": False,
            "status": response.status_code,
            "model": model,
            "message": upstream_problem(name, credential, response.status_code, response.text),
        }

    async def chat_title(
        self,
        model: str,
        instructions: str,
        text: str,
        *,
        api: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> str:
        return await self.text_completion(
            model, instructions, text, max_tokens=1024, timeout=30, api=api, reasoning_effort=reasoning_effort
        )

    async def text_completion(
        self,
        model: str,
        instructions: str,
        text: str,
        *,
        max_tokens: int,
        timeout: float,
        api: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> str:
        """One tool-free generation, without starting a coding-agent container."""
        use_responses = api == "openai-responses" if api is not None else model.startswith("copilot/")
        endpoint = "responses" if use_responses else "chat/completions"
        request = {
            "model": model,
            "stream": False,
            **(
                {"instructions": instructions, "input": text, "max_output_tokens": max_tokens}
                if use_responses
                else {
                    "messages": [
                        {"role": "system", "content": instructions},
                        {"role": "user", "content": text},
                    ],
                    "max_completion_tokens": max_tokens,
                }
            ),
        }
        if reasoning_effort is not None:
            if use_responses:
                request["reasoning"] = {"effort": reasoning_effort}
            else:
                request["reasoning_effort"] = reasoning_effort
        response = await shared().post(
            f"{self.base_url}/v1/{endpoint}",
            json=request,
            headers=self._auth_headers(),
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
        if use_responses:
            return "".join(
                str(part.get("text", ""))
                for item in payload.get("output", [])
                if item.get("type") == "message"
                for part in item.get("content", [])
                if part.get("type") == "output_text"
            )
        choices = payload.get("choices") or []
        return str(choices[0].get("message", {}).get("content") or "") if choices else ""

    async def models(self) -> list[dict[str, Any]]:
        """Whatever the provider behind the gateway is willing to serve."""
        response = await shared().get(f"{self.base_url}/v1/models", headers=self._auth_headers(), timeout=15)
        response.raise_for_status()
        payload = response.json()
        # Wildcard entries describe integration routes, not selectable models.
        return [item for item in payload.get("data", []) if item.get("id") and "*" not in item["id"]]

    async def cli_tool(self, name: str, target: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Use a fresh private session; never forward client credentials or session IDs."""
        token = gateway_auth.admin_token() or settings.internal_token
        if not token:
            raise ValueError("CLI gateway bridge requires configured authentication")
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            return await self._cli_tool(client, name, target, arguments, token)

    async def _cli_tool(
        self, client: httpx.AsyncClient, name: str, target: str, arguments: dict[str, Any], token: str
    ) -> dict[str, Any]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {token}",
            "X-Denkzeug-Cli-Target": target,
        }
        url = f"{self.base_url}/internal/cli/mcp"
        initial = await client.post(
            url,
            headers=headers,
            timeout=30,
            json=_rpc(
                1,
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "denkzeug-cli-bridge", "version": "1"},
                },
            ),
        )
        _mcp_status(initial, "initialize")
        session = initial.headers.get("mcp-session-id")
        if not session:
            raise ValueError("Gateway did not create an MCP session")
        headers["Mcp-Session-Id"] = session
        try:
            version = _rpc_result(initial).get("protocolVersion")
            if not isinstance(version, str):
                raise ValueError("Invalid gateway protocol version")
            headers["MCP-Protocol-Version"] = version
            ready = await client.post(
                url, headers=headers, timeout=30, json=_rpc(None, "notifications/initialized")
            )
            _mcp_status(ready, "initialized")
            # Never retry this operation: the upstream may already have applied it.
            result = await client.post(
                url,
                headers=headers,
                timeout=620,
                json=_rpc(
                    2,
                    "tools/call",
                    {
                        "name": name,
                        "arguments": arguments,
                    },
                ),
            )
            _mcp_status(result, "tools/call")
            return _rpc_result(result)
        finally:
            with contextlib.suppress(httpx.HTTPError, TimeoutError):
                await client.delete(url, headers=headers, timeout=3)

    async def cli_tool_list(self, target: str) -> list[dict[str, Any]]:
        """Discover one target through the same authenticated bridge as CLI calls."""
        token = gateway_auth.admin_token() or settings.internal_token
        if not token:
            raise ValueError("CLI gateway bridge requires configured authentication")
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            return await self._mcp_tools(
                client,
                f"{self.base_url}/internal/cli/mcp",
                {"Authorization": f"Bearer {token}", "X-Denkzeug-Cli-Target": target},
                timeout=7,
            )

    async def mcp_tools(
        self,
        url: str | None = None,
        extra: dict[str, str] | None = None,
        *,
        timeout: float = 90,
    ) -> list[dict[str, Any]]:
        """One handshake against an MCP endpoint, for the tool picker."""
        target_url = url or settings.mcp_url
        merged = dict(extra or {})
        if target_url.startswith(self.base_url + "/") and not any(
            k.lower() == "authorization" for k in merged
        ):
            merged.update(self._auth_headers())
        return await self._mcp_tools(shared(), target_url, merged, timeout=timeout)

    async def _mcp_tools(
        self, client: httpx.AsyncClient, url: str, extra: dict[str, str] | None, *, timeout: float
    ) -> list[dict[str, Any]]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **(extra or {}),
        }
        request = client.build_request(
            "POST",
            url,
            headers=headers,
            timeout=timeout,
            json=_rpc(
                1,
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {
                        "extensions": {
                            "io.modelcontextprotocol/ui": {
                                "mimeTypes": ["text/html;profile=mcp-app"],
                            }
                        }
                    },
                    "clientInfo": {"name": "nautionette", "version": settings.version},
                },
            ),
        )
        handshake = await client.send(request, stream=True)
        session = handshake.headers.get("mcp-session-id")
        if session:
            headers["Mcp-Session-Id"] = session
            headers["MCP-Protocol-Version"] = "2025-06-18"
        try:
            try:
                await handshake.aread()
                _mcp_status(handshake, "initialize")
                version = _rpc_result(handshake).get("protocolVersion")
            finally:
                await handshake.aclose()
            if not isinstance(version, str) or not version:
                raise ValueError("the endpoint did not answer as an MCP server")
            headers["MCP-Protocol-Version"] = version
            initialized = await client.post(
                url, headers=headers, timeout=15, json=_rpc(None, "notifications/initialized")
            )
            _mcp_status(initialized, "initialized")
            tools = []
            cursor = None
            seen = set()
            for request_id in range(2, 102):
                listing = await client.post(
                    url,
                    headers=headers,
                    timeout=timeout,
                    json=_rpc(request_id, "tools/list", {"cursor": cursor} if cursor else {}),
                )
                _mcp_status(listing, "tools/list")
                body = _rpc_result(listing)
                if not isinstance(body.get("tools"), list) or any(
                    not isinstance(tool, dict)
                    or not isinstance(tool.get("name"), str)
                    or not isinstance(tool.get("description", ""), (str, type(None)))
                    for tool in body["tools"]
                ):
                    raise ValueError("MCP tools/list did not return tools")
                tools.extend(
                    {
                        **{
                            key: tool[key]
                            for key in ("inputSchema", "annotations", "title", "_meta", "server")
                            if key in tool
                        },
                        "name": tool.get("name", "?"),
                        "description": (tool.get("description") or "").strip().split("\n")[0][:200],
                    }
                    for tool in body["tools"]
                )
                cursor = body.get("nextCursor")
                if not cursor:
                    return tools
                if not isinstance(cursor, str):
                    raise ValueError("Invalid MCP pagination cursor")
                if cursor in seen:
                    raise ValueError("MCP tools/list repeated a cursor")
                seen.add(cursor)
            raise ValueError("MCP tools/list exceeded the page limit")
        finally:
            # Catalog and test sessions must not leave stdio child processes alive.
            if session:
                with contextlib.suppress(httpx.HTTPError, TimeoutError):
                    async with asyncio.timeout(3):
                        await client.delete(url, headers=headers, timeout=3)


gateway = GatewayClient()

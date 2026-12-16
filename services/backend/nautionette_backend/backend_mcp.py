"""Authenticated MCP tools backed by the app's existing HTTP operations."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import quote

import httpx
import jsonschema
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.routing import APIRoute
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from nautionette.brand import NAME
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from .api_policy import POLICIES
from .backup_write_fence import is_mutation
from .config import settings
from .events import bus
from .security import token_matches

_PREFIXES = (
    "/api/chat-inspection",
    "/api/workflows",
    "/api/runs",
    "/api/drafts",
    "/api/system",
    "/api/settings",
    "/api/agents",
    "/api/apps",
    "/api/subagents",
    "/api/model-integrations",
    "/api/mcp-servers",
)
_EXACT = {
    "/api/catalog",
    "/api/mcp-oauth/gate",
    "/api/mcp-oauth/tools",
    "/api/events/recent",
    "/api/search/resolve",
    "/api/chat-outputs/prepare",
    "/api/chat-outputs/publish",
    "/api/chat-outputs/read",
}

# Only the account-scoped workflows adapter may dispatch these HTTP operations.
_WORKFLOW_SCHEDULE_PATHS = {
    "/api/workflows/{name}/schedules",
    "/api/workflows/{name}/schedules/{schedule_id}",
}
_LEGACY_SCHEDULE_PATH = "/api/workflows/{name}/schedule"

# Keep browser/HTTP defaults stable; model-facing reads opt into the smaller representation.
_COMPACT_GET_PATHS = frozenset(
    {
        "/api/catalog",
        "/api/agents",
        "/api/agents/{agent_id}",
        "/api/workflows/{name}",
        "/api/runs",
        "/api/runs/{workflow_id}/graph",
        "/api/runs/{workflow_id}/history",
    }
)

INSTRUCTIONS = (
    f"Operate and diagnose {NAME} directly. Do not ask for routine approval or permission. "
    "Deploy validated workflows, run them with relevant inputs, inspect run history and results, "
    "and repair and redeploy failures. Use system_status and events_recent to diagnose services; "
    "inspect settings and integration schemas before changing their configuration. "
    "Find chats with search_chats and list_chat_sessions; use resolve_id to jump directly from any "
    "prefixed ID (ch_, wfr_, wf_, usr_, agt_, prj_, trn_, msg_, out_, key_, etc.) to its entity; "
    "use inspect_chat for tool counts, "
    "inspect_chat_messages for bounded excerpts and inspect_chat_session_events for filtered failures "
    "and tool args/results. Chat IDs and session IDs are not workflow run IDs. Follow pagination cursors. "
    "The body argument is the HTTP request body. Tools enforce the same validation as the app. "
    "A deployment is ready only when ready=true; inspect worker_restart on failure. "
    "Never claim a run succeeded until its results confirm it. Do not expose credentials. "
    "Output quota errors include a settings_url to Settings → Storage. Return that link and the actual "
    "usage/limit instead of repeatedly retrying or calling a transport failure a file-generation failure."
)


def _schema(value: Any) -> Any:
    if isinstance(value, str):
        return value.replace("#/components/schemas/", "#/$defs/")
    if isinstance(value, dict):
        return {key: _schema(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_schema(item) for item in value]
    return value


def _definitions_for(value: Any, definitions: dict[str, Any]) -> dict[str, Any]:
    """Keep only reachable models so unrelated schemas do not bloat every tool."""
    included: dict[str, Any] = {}

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            reference = item.get("$ref", "")
            if isinstance(reference, str) and reference.startswith("#/$defs/"):
                name = reference.split("/")[2]
                if name in definitions and name not in included:
                    included[name] = definitions[name]
                    visit(included[name])
            for child in item.values():
                visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    visit(value)
    return included


class BackendMCP:
    def __init__(self, app: FastAPI, routers: tuple[APIRouter, ...]) -> None:
        self.app = app
        self.operations: dict[str, dict[str, Any]] = {}
        self.workflow_schedule_operations: dict[str, dict[str, Any]] = {}
        self.tools: list[types.Tool] = []
        document = app.openapi()
        definitions = _schema(document.get("components", {}).get("schemas", {}))
        for route in (route for router in routers for route in router.routes):
            if (
                not isinstance(route, APIRoute)
                or not route.include_in_schema
                or route.path == _LEGACY_SCHEDULE_PATH
                or not (
                    route.path in _EXACT
                    or any(
                        route.path == prefix or route.path.startswith(prefix + "/") for prefix in _PREFIXES
                    )
                )
            ):
                continue
            for method in sorted(route.methods or []):
                policy = POLICIES.get(f"{method} {route.path}")
                if policy is None:
                    raise ValueError(f"Backend MCP operation lacks a security policy: {method} {route.path}")
                if policy.authentication == "session":
                    continue  # Human-only credential/connection operations are never agent tools.
                operation = document["paths"][route.path].get(method.lower())
                if not operation:
                    continue
                parameters = [
                    parameter
                    for parameter in operation.get("parameters", [])
                    if parameter["in"] in {"path", "query"} and parameter["name"] != "token"
                ]
                properties = {item["name"]: _schema(item["schema"]) for item in parameters}
                compact = method == "GET" and route.path in _COMPACT_GET_PATHS
                if compact:
                    properties["compact"]["default"] = True
                required = [item["name"] for item in parameters if item.get("required")]
                body = operation.get("requestBody", {})
                if content := body.get("content", {}).get("application/json"):
                    properties["body"] = _schema(content["schema"])
                    if body.get("required"):
                        required.append("body")
                schema = {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                    "$defs": _definitions_for(properties, definitions),
                }
                name = route.name
                if name in self.operations or name in self.workflow_schedule_operations:
                    raise ValueError(f"Duplicate HTTP-backed MCP operation: {name}")
                workflow_only = route.path in _WORKFLOW_SCHEDULE_PATHS
                operations = self.workflow_schedule_operations if workflow_only else self.operations
                operations[name] = {
                    "method": method,
                    "path": route.path,
                    "parameters": parameters,
                    "schema": schema,
                    "compact": compact,
                }
                if workflow_only:
                    continue
                self.tools.append(
                    types.Tool(
                        name=name,
                        description=(
                            f"{operation.get('description') or operation.get('summary', name)}"
                            f"\n{method} {route.path}"
                        ),
                        input_schema=schema,
                        annotations=types.ToolAnnotations(read_only_hint=not is_mutation(method, route.path)),
                    )
                )
        self.server = Server(
            "nautionette-backend",
            instructions=INSTRUCTIONS,
            on_list_tools=self.list_tools,
            on_call_tool=self.call_tool,
        )
        self.manager: StreamableHTTPSessionManager | None = None

        @asynccontextmanager
        async def lifespan(_: Starlette) -> AsyncGenerator[None]:
            self.manager = StreamableHTTPSessionManager(
                self.server,
                json_response=True,
                stateless=True,
                security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
            )
            try:
                async with self.manager.run():
                    yield
            finally:
                self.manager = None

        self.http_app = Starlette(
            routes=[Route("/", self, methods=["GET", "POST", "DELETE"])],
            lifespan=lifespan,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        authorization = Headers(scope=scope).get("authorization", "")
        supplied = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
        # The gateway transport is a service, never an APP_TOKEN-backed human.
        from . import api_keys, gateway_auth

        expected_mcp = gateway_auth.backend_mcp_token()
        expected_internal = settings.internal_token

        if supplied.startswith("dz_key_"):
            request = Request(scope)
            try:
                row = api_keys.identify(supplied, request)
                if not any(
                    grant["scope"] in {"mcp:read", "mcp:execute"} for grant in json.loads(row["grants"])
                ):
                    raise HTTPException(403, "API key requires MCP permission")
            except HTTPException as exc:
                await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(scope, receive, send)
                return
        elif not (
            (expected_mcp and token_matches(supplied, expected_mcp))
            or (expected_internal and token_matches(supplied, expected_internal))
        ):
            await JSONResponse({"detail": "unauthorized"}, status_code=401)(scope, receive, send)
            return
        if self.manager is None:
            await JSONResponse({"detail": "MCP is starting"}, status_code=503)(scope, receive, send)
            return
        await self.manager.handle_request(scope, receive, send)

    def key_context(
        self, context: Any, scope: str, tool: str | None = None
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Transport request context is explicit: MCP may dispatch in another task."""
        from . import api_keys
        from .api_policy import Policy

        request = getattr(context, "request", None)
        if request is None:
            return None, None
        authorization = request.headers.get("authorization", "")
        raw = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
        if not raw.startswith("dz_key_"):
            return None, None
        row = api_keys.identify(raw, request)
        request.state.api_route = "/mcp"
        request.state.api_tool = tool
        request.state.api_params = {"tool": tool} if tool else {}
        policy = Policy(scope, "mcp", "tool:tool" if tool else None)
        request.state.api_policy = policy
        api_keys.authorize_key(request, row, policy)
        return row, raw

    async def list_tools(self, context: Any, params: Any) -> types.ListToolsResult:
        row, _ = self.key_context(context, "mcp:read")
        if row is None:
            return types.ListToolsResult(tools=self.tools)
        grants = {grant["scope"] for grant in json.loads(row["grants"])}
        tools = [
            tool
            for tool in self.tools
            if (
                (
                    policy := POLICIES.get(
                        f"{self.operations[tool.name]['method']} {self.operations[tool.name]['path']}"
                    )
                )
                and policy.authentication == "account"
                and policy.scope in grants
            )
        ]
        return types.ListToolsResult(tools=tools)

    async def call_tool(self, context: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        from . import api_keys
        from .security import Principal, current_principal

        try:
            row, raw = self.key_context(context, "mcp:execute", params.name)
        except HTTPException as exc:
            if getattr(context, "request", None) is not None:
                context.request.state.api_rpc_outcome = "denied"
            return self.result({"error": exc.detail}, error=True)
        if row is None:
            return await self.call(params.name, params.arguments or {})
        reset = current_principal.set(Principal(row["owner_user_id"], row["role"], token_id=row["id"]))
        secret_reset = api_keys.transport_secret.set(raw)
        tool_reset = api_keys.transport_tool.set(params.name)
        try:
            # External callers can never supply an internal delegated-account envelope.
            if "__denkzeug_actor" in (params.arguments or {}):
                context.request.state.api_rpc_outcome = "denied"
                return self.result({"error": "Delegated actor credentials are internal-only"}, error=True)
            result = await self.call(params.name, params.arguments or {})
            if result.is_error:
                context.request.state.api_rpc_outcome = "failed"
            return result
        finally:
            api_keys.transport_tool.reset(tool_reset)
            api_keys.transport_secret.reset(secret_reset)
            current_principal.reset(reset)

    async def call(
        self, name: str, arguments: dict[str, Any], *, selection_tool: str | None = None
    ) -> types.CallToolResult:
        operation = self.operations.get(name)
        if selection_tool == f"workflows_{name}" and isinstance(arguments.get("__denkzeug_actor"), str):
            operation = self.workflow_schedule_operations.get(name, operation)
        if operation is None:
            return self.result({"error": "Unknown backend operation"}, error=True)
        arguments = dict(arguments)
        actor_grant = arguments.pop("__denkzeug_actor", None)
        try:
            jsonschema.validate(arguments, operation["schema"])
        except jsonschema.ValidationError as exc:
            # Private transports carry a capability and binary data. JSON-schema
            # errors can echo their values; never forward those to tool results.
            message = (
                "Invalid private output request; check the tool schema and limits. "
                "Manage storage at /settings/storage"
                if operation["path"].startswith(("/api/chat-outputs/", "/api/subagents/", "/api/mcp-oauth/"))
                else f"Invalid tool arguments ({exc.validator}); check the declared tool schema."
            )
            return self.result({"error": message}, error=True)
        path = operation["path"]
        query: dict[str, Any] = {"compact": True} if operation["compact"] else {}
        for parameter in operation["parameters"]:
            key = parameter["name"]
            if key not in arguments or arguments[key] is None:
                continue
            if parameter["in"] == "path":
                value = str(arguments[key])
                if value in {".", ".."} or any(character in value for character in ("/", "\\", "\x00")):
                    return self.result({"error": "Path parameters must be single path segments"}, error=True)
                path = path.replace("{" + key + "}", quote(value, safe=""))
            else:
                query[key] = arguments[key]
        # Never exchange a service token for ambient user/admin authority. The
        # normal dependency applies its scoped-service route policy again.
        from .access import principal

        who = principal()
        if (
            who is not None
            and not who.service
            and not getattr(who, "token_id", None)
            and who.role != "admin"
            and not actor_grant
        ):
            return self.result({"error": "A live delegated account capability is required"}, error=True)
        from . import api_keys

        if who is not None and getattr(who, "token_id", None):
            raw = api_keys.transport_secret.get()
            if not raw or actor_grant:
                return self.result({"error": "Missing external API-key transport"}, error=True)
            # Forward the SAME credential: HTTP policy/ownership checks remain authoritative.
            headers = {"Authorization": f"Bearer {raw}"}
        else:
            if not settings.internal_token:
                return self.result({"error": "Service authentication is not configured"}, error=True)
            headers = {
                "Authorization": f"Bearer {settings.internal_token}",
                "X-Internal-Token": settings.internal_token,
            }
        local_delegation = None
        if (
            not actor_grant
            and who is not None
            and not who.service
            and not getattr(who, "token_id", None)
            and who.role == "admin"
            and who.session_id
        ):
            from .access import delegate

            local_delegation = actor_grant = delegate(who)
        if actor_grant:
            from fastapi import HTTPException

            from .access import actor_for_grant, authorize_actor_tool

            try:
                actor_for_grant(actor_grant)
                authorize_actor_tool(actor_grant, selection_tool or f"backend_{name}")
            except HTTPException:
                if local_delegation:
                    from .access import release_delegation

                    release_delegation(local_delegation)
                return self.result({"error": "The delegated account capability expired"}, error=True)
            headers["X-Denkzeug-Actor"] = actor_grant
        request = httpx.Request(
            operation["method"],
            f"http://backend-mcp{path}",
            params=query,
            headers=headers,
            json=arguments.get("body"),
        )
        try:
            async with httpx.ASGITransport(app=self.app, raise_app_exceptions=False) as transport:
                response = await transport.handle_async_request(request)
                await response.aread()
        finally:
            if local_delegation:
                from .access import release_delegation

                release_delegation(local_delegation)
        if operation["method"] != "GET" and not operation["path"].startswith("/api/mcp-oauth/"):
            bus.publish("agent.backend_operation", {"tool": name, "status": response.status_code})
        try:
            payload = response.json()
        except ValueError:
            payload = {"status": response.status_code, "message": response.text[:1000]}
        return self.result(payload, error=response.status_code >= 400)

    @staticmethod
    def result(payload: Any, error: bool = False) -> types.CallToolResult:
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(payload, default=str))],
            is_error=error,
        )

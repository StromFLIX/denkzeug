"""The MCP face: the tools an agent calls, through agentgateway.

The REST side has to work without this, so a missing or broken MCP layer is
reported and skipped rather than allowed to take the service down.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any

import httpx
from nautionette.brand import NAME
from nautionette.schedule_request import ScheduleRequest
from pydantic import Field

from . import backend, store
from .validate import run_checks

log = logging.getLogger("workflow-mcp")

INSTRUCTIONS = (
    f"Author {NAME} workflows. Read before you write, validate before you write. "
    "When a workflow misbehaves, read its runs first: list_runs finds it, read_run shows "
    "every step it took. write_workflow validates and deploys directly, without approval. "
    "Check ready and worker_restart, then use run_workflow and read_run to verify real results. "
    "Repair failures and redeploy as needed. Do not ask for routine permissions or confirmations. "
    "Use the backend MCP tools for system diagnostics and configuration repairs. "
    "Make manual input forms human-readable with JSON Schema title, description, types and enum choices. "
    "Top-level string inputs may use x_resource: {kind: agent|chat} for searchable stable-ID references; "
    "scheduled runs recheck the account that saved the schedule and its access to each selection. "
    "List existing schedules before creating one; update an existing ID instead of replacing it. "
    "Re-save older schedules before publishing new resource fields. JSON Schema defaults do not "
    "automatically populate runtime inputs."
)


def _register(server: Any) -> None:
    from mcp.types import ToolAnnotations

    @server.tool(description="List deployed workflows and any legacy drafts that remain on the volume.")
    def list_workflows() -> str:
        return json.dumps({"workflows": store.list_workflows(), "drafts": store.list_drafts()}, default=str)

    @server.tool(
        description="Read workflow source and manifest. Use compact=false for the graph and recent runs."
    )
    def read_workflow(name: str, compact: bool = True) -> str:
        try:
            return json.dumps(store.read_workflow(name), default=str)
        except store.StoreError as exc:
            return json.dumps({"error": str(exc)})

    @server.tool(
        description=(
            "Check a workflow file without writing anything. Returns the ordered checks, any "
            "errors and the parsed manifest."
        )
    )
    def validate_workflow(name: str, code: str, files: dict[str, str] | None = None) -> str:
        try:
            store.check_name(name)
        except store.StoreError as exc:
            return json.dumps({"valid": False, "errors": [str(exc)]})
        return json.dumps(run_checks(name, code, files), default=str)

    @server.tool(
        description=(
            "Validate and deploy a complete workflow file immediately, then reload workers. "
            "Returns the diff, validation report, worker_restart and ready. No approval is needed. "
            "When ready is true, use run_workflow to test it and read_run to inspect results."
        )
    )
    async def write_workflow(
        name: str, code: str, message: str = "", files: dict[str, str] | None = None
    ) -> str:
        try:
            name = store.check_name(name)
        except store.StoreError as exc:
            return json.dumps({"published": False, "errors": [str(exc)]})
        try:
            result = await backend.post(
                f"/internal/workflows/{name}/deploy",
                {"code": code, "message": message, **({"files": files} if files is not None else {})},
            )
            return json.dumps(result, default=str)
        except httpx.HTTPError as exc:
            return _backend_error(exc)

    @server.tool(
        description=(
            "Start a deployed workflow with input matching its manifest. Returns workflow_id. "
            "Use read_run to inspect progress, failures and the final result; do not assume it succeeded."
        )
    )
    async def run_workflow(name: str, input: dict[str, Any] | None = None) -> str:
        try:
            name = store.check_name(name)
        except store.StoreError as exc:
            return json.dumps({"error": str(exc)})
        try:
            return json.dumps(await backend.post(f"/internal/workflows/{name}/run", {"input": input or {}}))
        except httpx.HTTPError as exc:
            return _backend_error(exc)

    # ScopedWorkflowMCP handles all live calls with a checked account capability.
    # These signatures are only for discovery; the SDK itself must fail closed.
    @server.tool(
        description="List a deployed workflow's schedules, including saved inputs and any legacy default ID.",
        annotations=ToolAnnotations(read_only_hint=True),
    )
    def list_workflow_schedules(name: str) -> str:
        return _require_account()

    @server.tool(
        description=(
            "Create an independent schedule for a deployed workflow. List schedules first; update an "
            "existing ID to change it. Use structured recurrence and the user's IANA timezone. "
            "If the outcome is uncertain, list schedules before retrying."
        ),
        annotations=ToolAnnotations(idempotent_hint=False),
    )
    def create_workflow_schedule(name: str, body: ScheduleRequest) -> str:
        return _require_account()

    @server.tool(
        description=(
            "Update recurrence and saved inputs by schedule ID (including legacy IDs). "
            "This replaces the saved inputs; pass the existing inputs to keep them."
        ),
    )
    def update_workflow_schedule(name: str, schedule_id: str, body: ScheduleRequest) -> str:
        return _require_account()

    @server.tool(description="Delete only the specified schedule, including a legacy default by its ID.")
    def delete_workflow_schedule(name: str, schedule_id: str) -> str:
        return _require_account()

    @server.tool(
        description="Delete a workflow and all its schedules, clean up settings and reload workers. "
        "Run history stays."
    )
    async def delete_workflow(name: str) -> str:
        try:
            name = store.check_name(name)
        except store.StoreError as exc:
            return json.dumps({"error": str(exc)})
        try:
            return json.dumps(await backend.post(f"/internal/workflows/{name}/delete", {}))
        except httpx.HTTPError as exc:
            return _backend_error(exc)

    @server.tool(
        description=(
            "List recent workflow run summaries, newest first. Pass a workflow name to filter. "
            "Follow next_cursor for more. Use read_run for one run or compact=false to include "
            "inputs, results and live execution metadata in the list."
        ),
        annotations=ToolAnnotations(read_only_hint=True),
    )
    async def list_runs(
        workflow: str = "",
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        compact: bool = True,
        cursor: str = "",
    ) -> str:
        # ScopedWorkflowMCP dispatches all live calls through the account-scoped
        # backend adapter; the SDK uses this signature for MCP discovery.
        try:
            return json.dumps(await backend.get("/internal/runs", workflow=workflow, limit=limit))
        except httpx.HTTPError as exc:
            return json.dumps({"error": f"could not read run history: {exc}"})

    @server.tool(
        description=(
            "Read one run's timing, outcome and activity failures. Use compact=false to inspect "
            "recorded inputs and results before changing a workflow that failed."
        ),
        annotations=ToolAnnotations(read_only_hint=True),
    )
    async def read_run(
        workflow_id: str,
        limit: Annotated[int, Field(ge=1, le=2000)] = 200,
        compact: bool = True,
    ) -> str:
        try:
            return json.dumps(
                await backend.get(f"/internal/runs/{workflow_id}", limit=limit, compact=compact)
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return json.dumps({"error": f"no run with id {workflow_id}"})
            return json.dumps({"error": f"could not read run {workflow_id}: {exc}"})
        except httpx.HTTPError as exc:
            return json.dumps({"error": f"could not read run {workflow_id}: {exc}"})


def _require_account() -> str:
    raise PermissionError("A live account-scoped agent capability is required")


def _backend_error(error: httpx.HTTPError) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        try:
            detail = error.response.json().get("detail", "Backend operation failed")
        except ValueError:
            detail = "Backend operation failed"
        return json.dumps({"ok": False, "status": error.response.status_code, "error": detail}, default=str)
    return json.dumps({"ok": False, "error": "The backend could not be reached"})


def build_app() -> Any | None:
    """The MCP ASGI app, or None when the MCP layer is unavailable."""
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.server.transport_security import TransportSecuritySettings
    except Exception as exc:  # noqa: BLE001 - never let the REST API die with the MCP layer
        log.warning("MCP layer unavailable: %s", exc)
        return None

    server = MCPServer(name="nautionette-workflows", instructions=INSTRUCTIONS)
    _register(server)
    # Stateless JSON over HTTP: agentgateway fronts this, so no sessions, and no
    # host pinning on an internal network.
    return server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

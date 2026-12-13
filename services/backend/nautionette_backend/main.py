"""The backend: the only service that publishes a port.

Auth, chats, workflows, triggers and the stream back to the clients all live
here. It never touches the Docker socket; the broker does that.

This module only assembles the app; every route lives in `routers/`.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from nautionette.brand import NAME
from nautionette.telemetry import install_log_context, instrument_app

from . import (
    access,
    agent_profiles,
    api_keys,
    artcraft,
    auth,
    auth_mail,
    backup_controller,
    backup_write_fence,
    cli_sessions,
    dream_workflow,
    github_mentions,
    mcp_oauth,
    mcp_servers,
    model_tiers,
    output_maintenance,
    pi_packages,
    runs,
    self_healing,
    worktree_maintenance,
)
from .access_logging import install as install_access_logging
from .api_policy import annotate_openapi, validate_routes
from .backend_mcp import BackendMCP
from .background import drain, spawn
from .chat_search import search
from .clients.http import close_shared
from .config import settings
from .conversations import recover_chat_agents, recover_interrupted
from .events import bus
from .integrations import bootstrap
from .routers import ROUTERS, system
from .runtime_telemetry import ResponseStartTiming, observe_event_loop
from .security import AccountBoundaryMiddleware

install_access_logging()
install_log_context()


def initialize_workflow_storage() -> None:
    """Prepare the volume without installing or changing workflow definitions."""
    (Path(settings.workflows_dir) / ".drafts").mkdir(parents=True, exist_ok=True)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    if not settings.internal_token:
        raise ValueError("INTERNAL_TOKEN is required for authenticated internal services")
    validate_routes(app)
    with backup_write_fence.write():
        auth.initialize()
        agent_profiles.ensure_system_agents()
        Path(settings.artifacts_dir).mkdir(parents=True, exist_ok=True)
        initialize_workflow_storage()
        recover_interrupted()
        pi_packages.recover_installations()
        artcraft.recover_installations()
        runs.resume_unfinished()
        self_healing.resume_pending()
    spawn(backup_controller.maintain(), name="backup-storage-maintenance")
    spawn(api_keys.maintenance(), name="api-key-audit-retention")
    spawn(auth_mail.maintenance(), name="account-mail-maintenance")
    spawn(access.account_maintenance(), name="account-access-maintenance")
    spawn(cli_sessions.reap(), name="cli-lease-recovery")
    spawn(artcraft.maintenance(), name="creative-app-maintenance")
    spawn(recover_chat_agents(), name="chat-agent-recovery")
    spawn(github_mentions.consume(), name="github-mention-inbox")
    spawn(output_maintenance.run(), name="output-storage-maintenance")
    spawn(worktree_maintenance.run(), name="worktree-retention")
    spawn(mcp_oauth.maintenance(), name="mcp-oauth-maintenance")
    spawn(search.run(), name="conversation-search-indexer")
    spawn(observe_event_loop(), name="event-loop-telemetry")
    # agentgateway may still be starting, so this retries in the background
    # rather than holding the port closed.
    spawn(bootstrap(), name="integration-bootstrap")
    spawn(model_tiers.maintenance(), name="model-tiers-maintenance")
    spawn(runs.poll_scheduled_runs(), name="schedule-discovery")
    spawn(runs.reconcile_schedules(), name="schedule-reconciliation")
    spawn(dream_workflow.serve(), name="dream-system-worker")
    spawn(runs.reconcile_deliveries(), name="workflow-result-delivery")
    bus.publish("system.start", {"version": settings.version})
    async with backend_mcp.http_app.router.lifespan_context(backend_mcp.http_app):
        spawn(mcp_servers.bootstrap_backend(), name="backend-mcp-bootstrap")
        system.refresh_snapshot()
        try:
            yield
        finally:
            await drain()
            await close_shared()


app = FastAPI(
    title=NAME,
    version=settings.version,
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url=None,
    swagger_ui_oauth2_redirect_url="/api/docs/oauth2-redirect",
    openapi_url="/api/openapi.json",
)

# Web uses same-origin HttpOnly sessions; packaged clients use bearer sessions.
# Credentialed cross-origin cookies are intentionally not enabled.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Denkzeug-Account"],
)

app.add_middleware(backup_write_fence.BackupWriteFenceMiddleware)
app.add_middleware(AccountBoundaryMiddleware)
app.add_middleware(ResponseStartTiming)


@app.exception_handler(RequestValidationError)
async def account_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Pydantic's default error includes submitted values, including passwords and
    # recovery tokens. Never reflect those into responses or telemetry.
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                {"loc": list(error["loc"]), "type": error["type"], "msg": error["msg"]}
                for error in exc.errors()
            ]
        },
    )


for router in ROUTERS[:-1]:
    app.include_router(router)

backend_mcp = BackendMCP(app, ROUTERS[:-1])
app.mount("/mcp", backend_mcp.http_app)
app.include_router(ROUTERS[-1])
validate_routes(app)
annotate_openapi(app)
instrument_app(app, "nautionette-backend")

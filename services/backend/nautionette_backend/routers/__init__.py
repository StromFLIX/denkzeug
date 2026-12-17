"""The HTTP surface, one router per thing the app is about.

`frontend` is last on purpose: its catch-all would otherwise swallow the rest.
"""

from __future__ import annotations

from .. import access, cli_pairing
from . import (
    agents,
    apps,
    artcraft,
    auth,
    backups,
    chat_inspection,
    chat_outputs,
    chats,
    cli,
    delegation,
    frontend,
    gateway,
    github_setup,
    internal,
    mcp_oauth_public,
    model_tiers,
    operational,
    pi_packages,
    projects,
    runs,
    search,
    settings,
    speech,
    storage,
    subagents,
    system,
    tokens,
    usage,
    workflows,
)

ROUTERS = (
    access.router,
    auth.router,
    tokens.router,
    cli.router,
    cli.installer_router,
    cli_pairing.router,
    system.router,
    settings.router,
    usage.router,
    storage.router,
    backups.router,
    backups.phase_router,
    backups.bootstrap_restore_router,
    agents.router,
    apps.router,
    subagents.router,
    pi_packages.router,
    artcraft.router,
    gateway.router,
    model_tiers.router,
    mcp_oauth_public.router,
    chats.router,
    speech.router,
    chat_outputs.router,
    chat_inspection.router,
    search.router,
    workflows.router,
    runs.router,
    internal.router,
    delegation.router,
    operational.router,
    projects.router,
    github_setup.router,
    frontend.router,
)

__all__ = ["ROUTERS"]

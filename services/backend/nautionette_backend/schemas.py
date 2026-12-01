"""Typed Pydantic v2 API schemas for Denkzeug backend endpoints."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class OkResponse(BaseModel):
    ok: bool = True


class StatusResponse(BaseModel):
    status: str


# ------------------------------------------------------------------ system / runtime


class HealthzResponse(BaseModel):
    status: str
    version: str
    build_commit: str | None = None
    release_tag: str | None = None
    environment: str
    chat_draining: bool


class ComponentHealth(BaseModel):
    name: str
    status: str
    detail: Any = None


class SystemStatusResponse(BaseModel):
    version: str
    build_commit: str | None = None
    release_tag: str | None = None
    environment: str
    auth_enabled: bool
    model: str
    model_key_present: bool
    components: list[ComponentHealth]
    agent_sets: list[dict[str, Any]]
    checked_at: str
    stale: bool = False


class RecentEventsResponse(BaseModel):
    events: list[dict[str, Any]]


class WorkerRestartResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    restarted: bool | None = None
    ok: bool | None = None


class McpAppsRuntimeResponse(BaseModel):
    sandbox_url: str
    capabilities: dict[str, dict[str, Any]]


# ------------------------------------------------------------------ search / speech


class ChatSearchHit(BaseModel):
    chat_id: str
    title: str
    message_id: str | None = None
    excerpt: str
    match: str
    score: float


class SemanticSearchStatus(BaseModel):
    state: str
    pending: int


class ChatSearchResponse(BaseModel):
    results: list[ChatSearchHit]
    semantic: SemanticSearchStatus


class SpeechCapabilitiesResponse(BaseModel):
    languages: list[str]
    max_seconds: int
    max_bytes: int


# ------------------------------------------------------------------ auth / accounts


class PublicUser(BaseModel):
    id: str
    username: str
    display_name: str
    email: str | None = None
    email_verified: bool
    role: str
    status: str
    must_change_password: bool
    created_at: float


class PublicUserWithSignIn(PublicUser):
    last_sign_in: float | None = None


class AuthMetaResponse(BaseModel):
    setup_required: bool
    registration_mode: str
    mail_available: bool
    providers: list[dict[str, Any]]
    native_min_version: int


class AuthMeResponse(BaseModel):
    user: PublicUser
    session_id: str | None = None
    csrf_token: str


class AuthSessionResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    user: PublicUser | None = None
    session_id: str | None = None
    csrf_token: str | None = None
    access_token: str | None = None
    refresh_token: str | None = None
    expires_in: int | None = None


class RefreshTokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    expires_in: int


class SignedOutResponse(BaseModel):
    signed_out: bool


class RevokedCountResponse(BaseModel):
    revoked: bool
    count: int


class InvitationPreviewResponse(BaseModel):
    role: str
    expires_at: float


class VerifiedResponse(BaseModel):
    verified: bool


class AcceptedResponse(BaseModel):
    accepted: bool


class MessageResponse(BaseModel):
    message: str


class PasswordResetResponse(BaseModel):
    reset: bool
    message: str


class PasswordChangedResponse(BaseModel):
    changed: bool
    signed_out: bool


class AuthenticatedResponse(BaseModel):
    authenticated: bool


class ProfileUpdateResponse(BaseModel):
    user: PublicUser
    verification_required: bool
    email_verification_pending: bool


class QueuedResponse(BaseModel):
    queued: bool


class SecurityEventsResponse(BaseModel):
    events: list[dict[str, Any]]


class AuthSessionItem(BaseModel):
    id: str
    native: bool
    user_agent: str
    created_at: float
    last_seen_at: float
    expires_at: float
    current: bool


class AuthSessionsResponse(BaseModel):
    sessions: list[AuthSessionItem]


class RevokedResponse(BaseModel):
    revoked: bool


class UsersListResponse(BaseModel):
    users: list[PublicUserWithSignIn]
    total: int


class UserUpdateResponse(BaseModel):
    user: PublicUser
    automation_pause_pending: bool


class RecoveryCodeResponse(BaseModel):
    code: str
    expires_at: float


class InvitationSummary(BaseModel):
    id: str
    label: str
    email: str | None = None
    role: str
    created_at: float
    expires_at: float
    consumed_at: float | None = None
    revoked_at: float | None = None
    status: str


class InvitationsListResponse(BaseModel):
    invitations: list[InvitationSummary]


class InvitationCreateResponse(BaseModel):
    invitation: InvitationSummary
    code: str
    link: str | None = None


class AuthPolicyResponse(BaseModel):
    registration_mode: str
    mail_available: bool


class MailStatusResponse(BaseModel):
    configured: bool
    available: bool
    host: str
    port: int
    tls_mode: str
    from_address: str
    pending: int
    failed: int


# ------------------------------------------------------------------ delegation / subagents / projects


class WorkflowMcpTargetsResponse(BaseModel):
    targets: list[str]


class ActivityGrantResponse(BaseModel):
    grant: str
    read_only: bool


class SubagentLimits(BaseModel):
    subagent_max_depth: int
    subagent_max_width: int
    subagent_max_parallel: int


class SubagentListResponse(BaseModel):
    agents: list[dict[str, Any]]
    limits: SubagentLimits


class ProjectsListResponse(BaseModel):
    projects: list[dict[str, Any]]


# ------------------------------------------------------------------ worktrees / settings


class WorktreeCleanupRequest(BaseModel):
    dry_run: bool = True
    confirm: bool = False


class WorktreeStatusResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    enabled: bool | None = None
    policy: dict[str, Any] | None = None
    worktrees: list[dict[str, Any]] | None = None


# ------------------------------------------------------------------ agents / chats


class AgentConfigPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    image: str | None = None
    config: dict[str, Any] | None = None
    allowed_subagents: list[str] | None = None


class AgentProfileResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    description: str
    config: dict[str, Any]
    image: str = ""
    allowed_subagents: list[str] = Field(default_factory=list)
    resolved: dict[str, Any] | None = None
    created_at: float
    updated_at: float


class AgentsListResponse(BaseModel):
    agents: list[AgentProfileResponse]
    default_agent_id: str | None = None
    global_chat_defaults: dict[str, Any] = Field(default_factory=dict)
    chat_defaults: dict[str, Any] = Field(default_factory=dict)


class AgentDeleteResponse(BaseModel):
    deleted: str


class ChatDeleteResponse(BaseModel):
    deleted: str


class ChatListResponse(BaseModel):
    chats: list[dict[str, Any]]


class ChatMessagesResponse(BaseModel):
    messages: list[dict[str, Any]]


class ChatTitleRegenerateResponse(BaseModel):
    chat: dict[str, Any]
    changed: bool


# ------------------------------------------------------------------ workflows / runs


class RunActionResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    workflow_id: str
    status: str | None = None


class WorkflowDeleteResponse(BaseModel):
    deleted: str
    worker_restart: dict[str, Any] | None = None


class OAuthGateResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: Literal["ready", "waiting", "failed"]
    server: str | None = None


class OAuthToolsResponse(BaseModel):
    tools: list[dict[str, Any]]
    oauth_tools: list[str]

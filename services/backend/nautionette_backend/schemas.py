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


class ChatRecord(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    title: str
    agent_set: str
    model: str | None = None
    agent_id: str | None = None
    agent_name: str | None = None
    agent_customized: bool = False
    timeout_exempt: bool = False
    project_ids: list[str] = Field(default_factory=list)
    created_at: float
    updated_at: float


class ChatsListResponse(BaseModel):
    chats: list[ChatRecord]
    activity: dict[str, Any]
    agent_usage_7d: dict[str, int] = Field(default_factory=dict)


class ChatSnapshotResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    chat: ChatRecord
    messages: list[dict[str, Any]]
    active_turn: dict[str, Any] | None = None


class ChatDraftResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    revision: int
    mutation_id: str
    text: str = ""
    attachments: list[dict[str, Any]] = Field(default_factory=list)


class ChatProjectChangesResponse(BaseModel):
    model_config = ConfigDict(extra="allow")


class ChatNativeSessionEntriesResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    entries: list[dict[str, Any]]


class ChatAttachmentResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    mime_type: str


class ChatPromoteResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str


class ChatStopRequest(BaseModel):
    turn_id: str | None = None


# ------------------------------------------------------------------ workflows / runs


class RunActionResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    workflow_id: str
    status: str | None = None


class WorkflowRunRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    input: dict[str, Any] | None = None


class TerminateRunRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    reason: str | None = None


class RunListItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    workflow_id: str
    workflow: str
    trigger: str
    status: str
    created_at: float
    updated_at: float
    system: bool = False


class RunsListResponse(BaseModel):
    runs: list[RunListItem]
    next_cursor: str = ""
    temporal: list[dict[str, Any]] = Field(default_factory=list)


class RunDeliveryInfo(BaseModel):
    state: str
    chat_id: str | None = None


class RunDetailResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    run: dict[str, Any] | None = None
    system: bool
    temporal: dict[str, Any] | None = None
    delivery: RunDeliveryInfo | None = None
    history_status: str | None = None
    note: str | None = None
    statistics: dict[str, Any] | None = None


class RunGraphResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]]
    history_status: str | None = None
    warnings: list[str] | None = None


class RunHistoryResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    workflow_id: str | None = None


class WorkflowDeleteResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    deleted: bool | str
    worker_restart: dict[str, Any] | None = None


class WorkflowSettingsPatch(BaseModel):
    disabled: bool | None = None
    chat_mode: str | None = None


class WorkflowSettingsResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    disabled: bool = False
    chat_mode: str = "same"
    chat_id: str | None = None


class WorkflowSummary(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    schedules: list[dict[str, Any]] = Field(default_factory=list)
    schedule: dict[str, Any] | None = None
    settings: WorkflowSettingsResponse | None = None


class WorkflowsListResponse(BaseModel):
    workflows: list[WorkflowSummary]


class WorkflowDetailResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    code: str = ""
    manifest: dict[str, Any] | None = None
    graph: dict[str, Any] | None = None
    runs: list[dict[str, Any]] = Field(default_factory=list)
    settings: WorkflowSettingsResponse | None = None
    schedules: list[dict[str, Any]] = Field(default_factory=list)
    schedule: dict[str, Any] | None = None
    schedule_status: str | None = None


class WorkflowInputOptionItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    value: str
    label: str
    description: str | None = None


class WorkflowInputOptionsResponse(BaseModel):
    items: list[WorkflowInputOptionItem]
    next_offset: int | None = None
    selected: WorkflowInputOptionItem | None = None
    selection_available: bool | None = None


class WorkflowValidateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = ""
    code: str = ""


class WorkflowValidateResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    valid: bool | None = None
    checks: list[dict[str, Any]] | None = None
    errors: list[Any] | None = None
    manifest: dict[str, Any] | None = None


class WorkflowDeployResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    ready: bool | None = None
    worker_restart: dict[str, Any] | None = None


class ScheduleSaveResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    schedule_id: str | None = None
    id: str | None = None


class DraftsListResponse(BaseModel):
    drafts: list[dict[str, Any]]


class DraftDetailResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = None
    graph: dict[str, Any] | None = None
    previous_graph: dict[str, Any] | None = None


class DraftPublishResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    worker_restart: dict[str, Any] | None = None


class DraftDiscardResponse(BaseModel):
    model_config = ConfigDict(extra="allow")


class OAuthGateResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: Literal["ready", "waiting", "failed"]
    server: str | None = None


class OAuthToolsResponse(BaseModel):
    tools: list[dict[str, Any]]
    oauth_tools: list[str]


class OAuthStartResponse(BaseModel):
    id: str
    status: str
    expires_in: int


class OAuthPollResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: str
    message: str | None = None
    device: dict[str, Any] | None = None
    authorization: dict[str, Any] | None = None


class OAuthCallbackResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: str | None = None


# ------------------------------------------------------------------ usage analytics


class UsageMetricsResponse(BaseModel):
    tokens: dict[str, int] | None = None
    cost: dict[str, float] | None = None
    executions: int
    responses: int
    reports: int


class UsageFacetOption(BaseModel):
    id: str
    label: str


class UsageFacetsResponse(BaseModel):
    models: list[UsageFacetOption]
    agents: list[UsageFacetOption]
    workflows: list[UsageFacetOption]
    users: list[UsageFacetOption]


class UsagePricingResponse(BaseModel):
    available: bool
    source: str
    fetched_at: float | None = None
    priced_tokens: int
    unpriced_tokens: int
    unpriced_models: list[str]


class UsageDayResponse(UsageMetricsResponse):
    date: str
    chats: dict[str, int] | None = None
    workflows: dict[str, int] | None = None
    series: list[int | float] | None = None


class UsageChartSeriesItem(BaseModel):
    id: str | None = None
    label: str
    total: int | float
    count: int | None = None


class UsageChartResponse(BaseModel):
    group: str
    metric: str
    series: list[UsageChartSeriesItem]


class UsageRowResponse(UsageMetricsResponse):
    id: str
    label: str
    created_at: float
    model: str | None = None
    agent: str | None = None
    agent_name: str | None = None
    agent_set: str | None = None
    workflow: str | None = None
    trigger: str | None = None
    user: str | None = None
    user_name: str | None = None
    state: str | None = None
    workload: str | None = None
    href: str | None = None


class UsageReportResponse(BaseModel):
    start: str
    end: str
    timezone: str
    admin: bool
    summary: UsageMetricsResponse
    pricing: UsagePricingResponse
    daily: list[UsageDayResponse]
    chart: UsageChartResponse | None = None
    facets: UsageFacetsResponse
    group: str
    rows: list[UsageRowResponse]
    count: int
    offset: int
    limit: int


# ------------------------------------------------------------------ chat inspection


class BoundedText(BaseModel):
    text: str
    truncated: bool
    total_chars: int
    offset: int
    next_offset: int | None = None


class ToolUsageCount(BaseModel):
    name: str | None = None
    calls: int


class SessionStateCount(BaseModel):
    state: str
    count: int


class ChatInspectionSummary(BaseModel):
    id: str
    title: str
    model: str | None = None
    agent_set: str
    agent_id: str | None = None
    agent_name: str | None = None
    created_at: float
    updated_at: float
    last_activity_at: float | None = None
    project_ids: list[str]
    timeout_exempt: bool
    queue_paused: int
    message_count: int
    failed_session_count: int
    session_count: int
    session_states: list[SessionStateCount]
    tool_call_count: int
    tools_used: list[ToolUsageCount]
    distinct_tool_count: int
    tools_used_truncated: bool
    tool_error_count: int


class ChatInspectionSearchResponse(BaseModel):
    chats: list[ChatInspectionSummary]
    next_offset: int | None = None


class ChatSessionSummary(BaseModel):
    id: str
    chat_id: str
    state: str
    stop_requested: int
    created_at: float
    title: str
    model: str | None = None
    agent_set: str | None = None
    reasoning_effort: str | None = None
    runtime_owner: bool | None = None
    tool_call_count: int
    tools_used: list[ToolUsageCount]
    distinct_tool_count: int
    tools_used_truncated: bool
    tool_error_count: int
    has_error: bool
    last_error_seq: int | None = None


class ChatSessionListResponse(BaseModel):
    sessions: list[ChatSessionSummary]
    next_offset: int | None = None


class ChatToolsListResponse(BaseModel):
    tools: list[ToolUsageCount]
    next_offset: int | None = None


class ChatInspectionMessage(BaseModel):
    id: str
    role: str
    content: BoundedText
    created_at: float
    error: BoundedText | None = None


class ChatInspectionMessagesResponse(BaseModel):
    messages: list[ChatInspectionMessage]
    next_offset: int | None = None


class ChatSessionHeader(BaseModel):
    id: str
    chat_id: str
    state: str


class ChatSessionEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    seq: int
    type: str | None = None
    id: str | None = None
    name: str | None = None
    ok: bool | None = None
    error: BoundedText | Any = None
    reason: str | None = None
    exit_code: int | None = None
    signal: str | None = None
    attempt: int | None = None
    message: BoundedText | None = None
    detail: BoundedText | None = None
    data: BoundedText | None = None


class ChatSessionEventsResponse(BaseModel):
    session: ChatSessionHeader
    events: list[ChatSessionEvent]
    next_after_seq: int | None = None

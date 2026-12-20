"""Typed Pydantic v2 API schemas for Denkzeug backend endpoints."""

from __future__ import annotations

from typing import Annotated, Any, Literal, NotRequired

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool, StrictInt, StringConstraints
from typing_extensions import TypedDict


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


class SQLiteSchemaStatus(BaseModel):
    current: int
    target: int


class SystemStatusResponse(BaseModel):
    version: str
    sqlite_schema: SQLiteSchemaStatus
    build_commit: str | None = None
    release_tag: str | None = None
    environment: str
    auth_enabled: bool
    model: str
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


class ResolvedEntity(BaseModel):
    kind: str
    prefix: str | None = None
    id: str
    title: str
    subtitle: str
    route: str
    owner_user_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ResolveIdResponse(BaseModel):
    query: str
    recognized_prefix: str | None = None
    recognized_kind: str | None = None
    match: ResolvedEntity | None = None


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
    backup_restore_available: bool = False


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


class AgentIdentity(BaseModel):
    id: str
    name: str


class SubagentSummary(AgentIdentity):
    description: str


class SubagentListResponse(BaseModel):
    agents: list[SubagentSummary]
    limits: SubagentLimits


class ProjectsListResponse(BaseModel):
    projects: list[dict[str, Any]]


class GitHubAppStatusResponse(BaseModel):
    id: str
    app_id: str
    installation_id: str
    slug: str
    configured: bool
    installation_status: str
    account: str
    automatic: bool
    public_url: str
    webhook: dict[str, Any] = Field(default_factory=dict)
    mention_user_ids: list[int] = Field(default_factory=list)
    mention_acknowledge: bool = True
    mention_inbox: dict[str, Any] | None = None
    install_url: str = ""


class GitHubRepositoryResponse(BaseModel):
    id: int | None = None
    full_name: str | None = None
    private: bool | None = None
    default_branch: str | None = None


class GitHubRepositoriesResponse(BaseModel):
    connection_id: str
    total_count: int
    repositories: list[GitHubRepositoryResponse]


# ------------------------------------------------------------------ worktrees / settings


class WorktreeCleanupRequest(BaseModel):
    dry_run: StrictBool = True
    confirm: StrictBool = False


class SettingsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    default_model: str | None = None
    default_agent_set: str | None = None
    default_agent_id: str | None = None
    default_reasoning_effort: str | None = None
    default_tools: list[str] | None = None
    default_project_ids: list[str] | None = None
    subagent_max_depth: StrictInt | None = None
    subagent_max_width: StrictInt | None = None
    subagent_max_parallel: StrictInt | None = None
    model_failover_sticky_enabled: StrictBool | None = None
    model_failover_sticky_minutes: StrictInt | None = None
    history_chars: int | str | None = None
    compaction_enabled: StrictBool | None = None
    compaction_reserve_tokens: StrictInt | None = Field(default=None, ge=0, le=2**53 - 1)
    compaction_keep_recent_tokens: StrictInt | None = Field(default=None, ge=0, le=2**53 - 1)
    show_system_workflows: StrictBool | None = None
    show_system_agents: StrictBool | None = None
    git_authorship_mode: str | None = None
    git_human_name: str | None = None
    git_human_email: str | None = None
    git_automation_name: str | None = None
    git_automation_email: str | None = None
    worktree_cleanup_enabled: StrictBool | None = None
    worktree_cleanup_clean_enabled: StrictBool | None = None
    worktree_cleanup_clean_days: StrictInt | None = None
    worktree_cleanup_changed_enabled: StrictBool | None = None
    worktree_cleanup_changed_days: StrictInt | None = None
    worktree_cleanup_interval_hours: StrictInt | None = None
    worktree_cleanup_batch_size: StrictInt | None = None


class SettingsResponse(BaseModel):
    settings: dict[str, Any]
    defaults: dict[str, Any]


class OutputStoragePolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    global_limit_bytes: int | None = None
    chat_limit_bytes: int | None = None
    max_file_bytes: int | None = None
    max_publication_bytes: int | None = None
    minimum_free_bytes: int | None = None
    retention_days: int | None = None
    retention_keep_latest: bool | None = None


class OutputStoragePolicyResponse(BaseModel):
    policy: dict[str, Any]


class CopilotLoginStartRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = None
    instance: str | None = None
    enterprise_domain: str | None = None


class ModelIntegrationRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    model: str | None = None
    region: str | None = None


class OAuthToolsRequest(BaseModel):
    targets: list[str] | None = None


class McpServerRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    transport: str | None = None
    url: str | None = None
    token: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str | None] | None = None
    headers: dict[str, str | None] | None = None


class WorktreeStatusResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    enabled: bool | None = None
    policy: dict[str, Any] | None = None
    worktrees: list[dict[str, Any]] | None = None


# ------------------------------------------------------------------ agents / chats


ToolExposureMode = Literal["direct", "searchable"]
ToolExposureKey = Annotated[str, Field(min_length=1, max_length=256)]


class ToolExposurePolicy(BaseModel):
    """How already-allowed federated MCP tools reach the model; not an allowlist."""

    model_config = ConfigDict(extra="forbid", strict=True)

    default: ToolExposureMode = "direct"
    groups: dict[ToolExposureKey, ToolExposureMode] = Field(default_factory=dict, max_length=2000)
    tools: dict[ToolExposureKey, ToolExposureMode] = Field(default_factory=dict, max_length=2000)


ChatListName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)]


class AgentConfigPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    image: str | None = None
    chat_list_name: ChatListName | None = None
    config: dict[str, Any] | None = None
    allowed_subagents: list[str] | None = None


class AgentProfileResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    description: str
    config: dict[str, Any]
    image: str = ""
    chat_list_name: str = ""
    system: bool = False
    model_source: Literal["chat", "agent"] | None = None
    allowed_subagents: list[str] = Field(default_factory=list)
    resolved: dict[str, Any] | None = None
    created_at: float
    updated_at: float


class AgentVisibilityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hidden: StrictBool


class AgentsListResponse(BaseModel):
    agents: list[AgentProfileResponse]
    hidden_agent_ids: list[str] = Field(default_factory=list)
    default_agent_id: str | None = None
    global_chat_defaults: dict[str, Any] = Field(default_factory=dict)
    chat_defaults: dict[str, Any] = Field(default_factory=dict)


class AgentSummary(SubagentSummary):
    model: str | None = None
    system: bool = False


class CompactAgentsListResponse(BaseModel):
    agents: list[AgentSummary]
    default_agent_id: str | None = None


class AgentDeleteResponse(BaseModel):
    deleted: str


class ChatWorkflowRun(BaseModel):
    workflow: str
    workflow_id: str
    attempt: int
    status: str


CliEffort = Literal["off", "minimal", "low", "medium", "high", "xhigh", "max"]


class ChatCliModel(BaseModel):
    id: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=256)
    efforts: list[CliEffort] = Field(max_length=7)
    images: bool


class ChatCliRuntime(BaseModel):
    model: str = Field(min_length=1, max_length=256)
    reasoning: CliEffort
    models: list[ChatCliModel] = Field(max_length=512)
    tools: list[Annotated[str, Field(max_length=160)]] = Field(max_length=256)
    tool_previews: bool
    server_host: str | None = Field(default=None, max_length=256)
    device_host: str | None = Field(default=None, max_length=256)


class ChatCliConnection(BaseModel):
    connected: bool
    browser_enabled: bool
    device_name: str | None = None
    session_id: str | None = None
    runtime: ChatCliRuntime | None = None
    runtime_current: bool = False
    selection_pending: bool = False
    selection_error: bool = False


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
    tool_exposure: ToolExposurePolicy | None = None
    source_workflow: str | None = None
    workflow_run: ChatWorkflowRun | None = None
    cli: ChatCliConnection | None = None
    project_ids: list[str] = Field(default_factory=list)
    created_at: float
    updated_at: float


class AgentActivityCountsResponse(BaseModel):
    running: int
    queued: int
    unread: int


class ChatActivityResponse(AgentActivityCountsResponse):
    agents: dict[str, AgentActivityCountsResponse] = Field(default_factory=dict)


class ChatListCli(BaseModel):
    server_host: str | None = None
    device_host: str | None = None


class ChatListRecord(ChatRecord):
    workspace_file_count: int = 0
    cli_origin: ChatListCli | None = None


class ChatsListResponse(BaseModel):
    chats: list[ChatListRecord]
    activity: ChatActivityResponse
    agent_usage_7d: dict[str, int] = Field(default_factory=dict)
    archived_count: int | None = None


class ChatSnapshotRecord(ChatRecord):
    queue_paused: Literal[0, 1]
    read_revision: int
    reasoning_effort: str | None
    system_prompt: str
    tools: list[str] | None
    packages: list[str]
    package_commands: list[dict[str, JsonValue]]
    parent_chat_id: str | None
    parent_chat_title: str | None
    promoted_to: str | None


class ChatMessageMetadata(TypedDict, extra_items=JsonValue):
    # Preserve renderer and workflow metadata without adding keys to saved messages.
    queued: NotRequired[bool]
    project_ids: NotRequired[list[str]]


class ChatMessageResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    chat_id: str
    role: str
    content: str
    meta: ChatMessageMetadata
    created_at: float


class ChatActiveTurnResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    chat_id: str
    user_id: str
    state: Literal["running"]
    steps: list[dict[str, JsonValue]]
    status: str
    # The database stores this flag as an integer; preserve the existing wire shape.
    stop_requested: Literal[0, 1]
    chat_activity: bool
    context: dict[str, JsonValue] | None
    timing: dict[str, JsonValue] | None
    sender_agent: dict[str, JsonValue] | None
    origin: dict[str, JsonValue] | None
    model_tier: dict[str, JsonValue] | None


class ChatOutputFile(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    mime_type: str
    role: Literal["file", "source", "preview"]
    size: int
    previewable: bool


class ChatOutputManifest(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    revision: int
    title: str
    summary: str
    source_app: str
    turn_id: str
    created_at: float
    files: list[ChatOutputFile]


class ChatSnapshotData(BaseModel):
    messages: list[ChatMessageResponse]
    active_turn: ChatActiveTurnResponse | None
    outputs: list[ChatOutputManifest]


class ChatSnapshotResponse(ChatSnapshotData):
    chat: ChatSnapshotRecord


class ChatSnapshotEvent(ChatSnapshotData):
    type: Literal["snapshot"]
    # The last frame after deletion has no chat. The REST endpoint returns 404.
    chat: ChatSnapshotRecord | None


class ChatMessageRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    text: str = ""
    message_id: str | None = None
    project_ids: list[str] = Field(default_factory=list)
    attachment_ids: list[str] = Field(default_factory=list)
    queue: bool = False


class ChatMessageAcceptedResponse(BaseModel):
    message: ChatMessageResponse
    turn_id: str
    created: bool | None = Field(default=None, description="Present for CLI browser prompts.")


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
    chat_id: str | None = None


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
    chat_id: str | None = None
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


class WorkflowSelfHealingSettings(BaseModel):
    enabled: bool = False
    max_attempts: int = Field(default=1, ge=1, le=10)
    model: str | None = None
    reasoning_effort: str | None = None


class WorkflowSelfHealingPatch(BaseModel):
    enabled: StrictBool | None = None
    max_attempts: StrictInt | None = Field(default=None, ge=1, le=10)
    model: str | None = None
    reasoning_effort: str | None = None


class WorkflowSelfHealAttemptResponse(BaseModel):
    id: str
    workflow: str
    root_workflow_id: str
    failed_workflow_id: str
    attempt: int
    max_attempts: int
    chat_id: str | None = None
    turn_id: str | None = None
    retry_workflow_id: str | None = None
    status: str
    error: str = ""
    created_at: float
    updated_at: float


class WorkflowSettingsPatch(BaseModel):
    chat_list_name: ChatListName | None = None
    disabled: bool | None = None
    chat_mode: str | None = None
    self_healing: WorkflowSelfHealingPatch | None = None


class WorkflowSettingsResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    disabled: bool = False
    chat_mode: str = "same"
    chat_list_name: str = ""
    chat_id: str | None = None
    self_healing: WorkflowSelfHealingSettings = Field(default_factory=WorkflowSelfHealingSettings)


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
    files: dict[str, str] = Field(default_factory=dict)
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
    files: dict[str, str] | None = None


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


class ScheduleListResponse(BaseModel):
    schedules: list[dict[str, Any]]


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


class ModelTestResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    ok: bool
    status: int | None = None
    model: str | None = None
    message: str


class McpProbeResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    ok: bool
    status: int | None = None
    message: str
    tool_names: list[str] | None = None
    stage: str | None = None
    reason: str | None = None


class McpServerItemResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    url: str
    transport: str
    managed: bool
    credential: dict[str, Any]
    tool_count: int
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, None] | None = None
    headers: dict[str, None] | None = None
    startup_scoped: bool | None = None
    oauth: dict[str, Any] | None = None


class McpServersPayloadResponse(BaseModel):
    servers: list[McpServerItemResponse]
    oauth_connections: dict[str, dict[str, Any]]
    fields: list[dict[str, Any]]
    stdio_fields: list[dict[str, Any]]
    storage_mode: str
    writable: bool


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


# ------------------------------------------------------------------ model tiers


class ModelTiersViewResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    ready: bool
    stale: bool
    fetched_at: float | None = None
    fetched_at_iso: str | None = None
    next_refresh_at: float | None = None
    next_refresh_at_iso: str | None = None
    last_attempt_at: float | None = None
    last_error: str | None = None
    source_url: str
    usage: dict[str, Any] | None = None
    method: dict[str, Any] | None = None
    stats: dict[str, Any] | None = None
    tiers: list[str]
    tier_labels: dict[str, str]
    levels: list[dict[str, Any]]
    failover: dict[str, Any]
    clusters: list[dict[str, Any]]
    models: list[dict[str, Any]]
    providers: dict[str, Any]
    benchmark: dict[str, Any] | None = None


# ------------------------------------------------------------------ local MCP apps


class LocalAppSummaryResponse(BaseModel):
    id: str
    title: str
    description: str
    active_revision: int
    archived: bool
    updated_at: float


class LocalAppRevisionSummaryResponse(BaseModel):
    revision: int
    title: str
    description: str
    change_note: str
    html_sha256: str
    created_at: float


class LocalAppRevisionDetailResponse(BaseModel):
    app_id: str
    revision: int
    title: str
    description: str
    html: str
    html_sha256: str
    input_schema: dict[str, Any]
    sample_data: dict[str, Any]
    change_note: str
    created_at: float
    csp: dict[str, list[str]]


class LocalAppUsageResponse(BaseModel):
    saved_results: int
    workflows: list[str]


class LocalAppsListResponse(BaseModel):
    apps: list[LocalAppSummaryResponse]


class LocalAppDetailResponse(BaseModel):
    app: LocalAppSummaryResponse
    revisions: list[LocalAppRevisionSummaryResponse]
    revision: LocalAppRevisionDetailResponse
    usage: LocalAppUsageResponse


class LocalAppInstanceResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    html: str
    input: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    title: str | None = None
    app_id: str | None = None
    revision: int | None = None
    source: str | dict[str, Any] | None = None
    html_sha256: str | None = None
    csp: dict[str, Any] | None = None


# ------------------------------------------------------------------ artcraft & chat outputs


class ArtcraftAppResponse(BaseModel):
    id: str
    name: str
    description: str
    repository: str
    bundled_version: str
    version: str
    latest_version: str | None = None
    update_available: bool
    update_error: str
    checked_at: float | None = None
    bundled: bool
    enabled: bool
    revision: int
    status: str
    pending_version: str | None = None
    error: str


class ArtcraftAppsListResponse(BaseModel):
    apps: list[ArtcraftAppResponse]
    architecture: str
    updates: dict[str, Any]


class ArtcraftApplyUpdatesResponse(ArtcraftAppsListResponse):
    queued: list[str]


class ArtcraftCleanupResponse(ArtcraftAppsListResponse):
    removed: int
    kept: int
    in_use: int
    failed: int
    total_after: int


class ArtcraftReleasesResponse(BaseModel):
    versions: list[str]


class ChatOutputsListResponse(BaseModel):
    outputs: list[dict[str, Any]]


class ChatOutputRevisionsResponse(BaseModel):
    revisions: list[dict[str, Any]]


class ToolServerSummaryResponse(BaseModel):
    name: str
    host: str
    count: int


class CatalogToolSummary(BaseModel):
    name: str
    server: str


class CatalogModelSummary(BaseModel):
    id: str
    api: str | None = None
    max_output_tokens: int | None = None
    reasoning_efforts: list[str] | None = None


class CatalogTierSummary(CatalogModelSummary):
    primary_model: str | None = None
    fallback_models: list[str] = Field(default_factory=list)
    available: bool = True


class CatalogServerSummary(BaseModel):
    name: str
    count: int


class CompactCatalogResponse(BaseModel):
    agent_sets: list[dict[str, Any]]
    default_agent_set: str | None = None
    models: list[CatalogModelSummary]
    model_tiers: list[CatalogTierSummary]
    default_model: str | None = None
    tools: list[CatalogToolSummary]
    tool_servers: list[CatalogServerSummary]
    agents: list[AgentIdentity]
    default_agent_id: str | None = None


class CatalogResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    agent_sets: list[dict[str, Any]]
    default_agent_set: str | None = None
    models: list[dict[str, Any]]
    model_discovery_complete: bool = False
    model_tiers: list[dict[str, Any]] = Field(default_factory=list)
    default_model: str | None = None
    gateways: list[str] = Field(default_factory=list)
    tools: list[dict[str, Any]]
    tool_servers: list[ToolServerSummaryResponse]
    context: dict[str, Any] = Field(default_factory=dict)
    agents: list[dict[str, Any]] = Field(default_factory=list)
    default_agent_id: str | None = None
    global_chat_defaults: dict[str, Any] = Field(default_factory=dict)
    chat_defaults: dict[str, Any] = Field(default_factory=dict)

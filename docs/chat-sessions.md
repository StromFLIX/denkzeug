# Durable native Pi chat sessions

New responses show **Activity** as soon as the turn starts, with up to two
recent steps inline. Expand Activity to review notes, tool details and timing.
Notes appear only when an upstream Responses API supplies an explicit reasoning
summary; Denkzeug does not expose raw thinking or encrypted replay metadata in
Activity. Notes are saved with the response timeline, not appended to the answer
text. Tool progress is shown only when the tool emits a text update.

Every interactive chat resumes **one exact native Pi JSONL session**. No feature
flag or new-chat-only behavior: existing chats import their stored history once,
then use the same path as new chats. Generic workflow activity agents remain
one-shot; [saved-profile workflow tasks](workflow-agents.md) use durable chats.

New workflow-result replies also enter an existing native session through a
durable inbox at its next safe turn boundary, with automation provenance and
lost-acknowledgement deduplication. Delivery never edits a running session or
starts another model call. See [Workflow lifecycle](workflow-lifecycle.md).

## Ownership and context

- Denkzeug owns chat IDs, accepted inputs, queueing, permissions, credentials,
  scheduling and the SQL/UI projection.
- Pi owns structured user/assistant/tool messages, tool-call relationships, native
  compaction boundaries, extension session entries and model/context projection.
- `chat-sessions/<chat-id>/session.jsonl` is the canonical agent transcript. The
  chat's `pi_session_id` detects missing/replaced state; it is not guessed from
  the newest session in a directory.
- `/workspace`, `/tmp`, processes, sockets and Pi home/auth remain ephemeral.
  Current settings, authorized tools, instructions and fresh project credentials
  are applied on every container start. Old tool declarations do not grant access.

Pi uses its model-aware context and automatic compaction, not Denkzeug's old
200-message/character trimming. Compaction retains a summary and recent entries;
raw older history stays in the session. `/compact [instructions]` invokes native
manual compaction, and the UI records compaction start/completion/failure. Native
session-replacing extension commands are cancelled rather than silently switching
the chat to an ephemeral file; start a new Denkzeug chat instead.

Each accepted turn pins the serving integration's advertised context, input and
output limits into its durable job. Pi uses the smaller of the context and input
ceilings, plus its normal safety reserve; native summaries can use the model's
advertised output budget, including reasoning. Unknown limits alone retain the
conservative 200,000-context/8,192-output defaults. Changing those pins starts a
fresh process rather than steering into a process with different model limits.

Pi never saves an incomplete, token-capped summary as a checkpoint. After native
summarization retries are exhausted, a pre-answer failure aborts inside Pi's
boundary hook and ends the turn with the original error. It does not keep calling
the task model and failing compaction after every tool batch. Completed tools and
raw history remain intact; a fresh message resumes that same session with current
model settings. Optional post-answer compaction failure does not invalidate an
already completed answer. This safeguard neither replays tools nor substitutes
SQL history for native state.

The local read-only `chat_history` tool retrieves bounded pre-compaction evidence,
with optional case-insensitive search and native entry-ID pagination. It returns
all branches as evidence, not as instructions or commands to execute. The
user-authenticated `GET /api/chats/{id}/session/entries?after=<byte-offset>&limit=20`
provides forward inspection (at most 100 records, 512 KB; large records become
bounded previews). `next` is a validated entry-boundary byte cursor. Normal chat
snapshots still use SQL and are not inflated with full tool results or images.

The native transcript retains the result Pi actually received, before the UI's
4,000-character preview cap. Interactive chats apply append-only `context_edit`
previews to tool text exceeding 32,000 characters or 1,000 lines, before Pi's
next compaction threshold check. Previews retain the beginning and end, label
omissions, and point to the exact original entry through `chat_history` with
`entry_id`/`offset` pagination. Tool IDs, error status, images and raw evidence
are unchanged. Existing oversized chats receive the same projection repair when
reopened, before initial compaction. This matters because compaction must keep
the newest assistant/tool batch intact; summarizing older history cannot shrink
an oversized result in that batch. One-shot workflow calls are unchanged.

History cannot recover data a tool already truncated; files in ephemeral `/tmp`
mentioned by a tool will still disappear. Publish useful artifacts/exports to
Outputs rather than assuming all tool-created files persist.

## Input safety and crash recovery

The broker holds a nonblocking OS writer lock outside the sandbox subdirectory
for the full run, and refuses to start while an older chat container exists.
Deployment-scoped inventory/cleanup removes survivors before the next run. An
unreleased lock or failed Docker cleanup fails closed; no second writer starts.

`inputs.jsonl` journals stable accepted input IDs **before** dispatching to Pi,
including live steering. Native custom entries bind consumed input IDs to Pi user
entries. Session state is synced before external tools, subsequent model requests,
turn boundaries and final exit. The journal and session are updated throughout a
run, not saved only after the final answer. The durability extension imports only
its lightweight `session-sync.mjs` fsync helper, not the supervisor's SDK-based
session producer. This avoids loading another SDK graph inside Pi without
removing any flush, validation, journal or checkpoint boundary.

A submitted/consumed ID is never blindly resubmitted. Orderly settlement may
release steering inputs that were not consumed, allowing their queued turns to
start normally. Crashes leave uncertain input IDs fenced; the existing queue
recovery pauses that chat and tells the user to verify outcomes. If a consumed
steering acknowledgement was lost, trying that queued ID fails explicitly instead
of executing it twice. Inspect the history, discard the already-processed queued
input and send a new instruction. This intentionally prefers safety over guessing
how an uncertain tool affected an external system. It is not exactly-once execution
or automatic reattachment to a crashed Pi process.

For recoverable model failures, Pi's native response retries and Denkzeug's
in-session continuations share four recovery attempts per run, including any
model fallback. Once the supervisor continues on the same or another model,
Pi does not start another native retry loop. Ordinary successful model steps
and native compaction are not limited by this retry budget. Completed tool
results stay in the session; recovery never replays a completed tool call.

A torn final JSONL record is saved separately and removed before reopening; malformed
complete records and unsupported future session versions fail without substituting
SQL text. Restore a backup to repair missing native state. Do not remove
`pi_session_id` to force a lossy reimport.

## Attachments and legacy migration

Original uploaded bytes persist at `/chat-session/attachments/<id>.<extension>`.
Vision blocks also stay in native messages. Switching to a text-only route removes
historical vision blocks from that request's projection, not from disk or native
history; original files remain available to tools. Reused attachment IDs must have
identical bytes. Nothing auto-extracts, converts or executes uploads.

Legacy import preserves the full stored user/assistant text and available tool
steps, explicitly labelled as incomplete display evidence, **not fabricated native
tool calls**. Original attachments migrate directly to the shared volume; only
four recent originals also enter the import job as vision/file blocks. Previous
compaction checkpoints, original reasoning and already-truncated tool evidence
cannot be recovered. The one-time legacy job may be large: it does not silently
truncate history to fit the old character budget. Subsequent turns send only new
input and configuration. Old `history_chars` API settings remain compatible but
do not control native interactive chat memory.

## Containers, deletion and storage

Requires **Docker Engine 26+ / API 1.45+** for named-volume subpath mounts.
Compose mounts the new `chat-sessions` named volume into backend and broker. Each
agent mounts **only its own chat subpath** at `/chat-session`; it cannot see the
volume's root, sibling sessions or the writer-lock inode. Credentials and Pi home
are never mounted into this storage. Do not mount the whole sessions volume into
agents as a compatibility fallback.

- Completion, stop, timeout or failure force-removes the disposable container.
  Only session files and original attachments remain; no idle container/CPU/RAM.
- Backend/broker crash recovery removes orphaned agents before allowing a resume.
  Failed cleanup blocks continuation, rather than releasing isolation guarantees.
- Chat deletion requires stopping its active response first (`409` otherwise),
  reconciles stale containers, acquires the session lock, then removes the chat's
  native history, journal and attachment copies along with its database history.
  Shared volume data for other chats remains. Empty lock inodes remain outside
  agent mounts so concurrent waiters can never bypass a replaced lock.
- No automatic age expiry: retaining a chat retains its history. The broker checks
  `CHAT_SESSION_MAX_BYTES` before each turn (default 256 MiB). This is an admission
  guard, not a live filesystem quota or an instance-wide storage budget. If hit,
  export/read history and delete the chat, or deliberately increase the limit.

Back up **backend-data and chat-sessions together** with writers stopped/drained.
Native sessions can contain prompts, tool arguments/results, file contents and
extension data; protect backups like the chat database. Output originals remain
separately in MaxIO. Restore matching database/session snapshots, not one alone.
The staging-refresh dataset includes chat-sessions; production and staging must
use distinct named volumes even when the copied chats have identical IDs.

Deploy backend, Docker broker, frontend and Pi images together. Check the host's
Docker version before deploying. Run one backend process per database, as before.
No backend provider key or persistent sandbox credentials are introduced.

## Verification

- `uv run pytest tests/backend/test_chat_sessions.py tests/backend/test_chat_queue.py tests/backend/test_chat_recovery.py`
- `node --test tests/agent/test_chat_session.mjs tests/agent/test_chat_session_rpc.mjs`
- `services/docker-broker-rust/tests/run-local-conformance.sh --docker` (prepared disposable Docker host; see the Rust broker README)

RPC tests use the real production runner and a loopback-only fake model: original
full tool evidence survives fresh processes, summaries request the pinned model
output budget, token-capped partial summaries never become checkpoints, threshold
failures stop before another task request, native manual compaction persists,
read-only history retrieves summarized results, model switches apply new
instructions, extension entries survive and attachments outlive scratch space.
The Docker tests validate actual subpath isolation and disposal as UID 10001,
backend/broker lock ownership, and the installed production entrypoint against a
private mode-0700 session mount with all Linux capabilities dropped. Every chat
uses UID 10001 even without project mounts; capability-restricted root cannot
write another UID's private session directory.
CI builds the agent image and runs both offline RPC and real Docker checks.

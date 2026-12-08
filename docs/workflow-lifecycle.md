# Workflow controls and result delivery

## Debugging retained executions

Open a run from **Workflows → Runs**. Desktop opens a wall-clock **Timings** view with a filter, failure shortcut and step zoom; **Graph** shows the observed execution graph. Narrow layouts use a compact **Steps** list instead. Both open the same recorded input, output/error, timing and attempts inspector. Inputs and outputs are loaded only for the selected step, correlated by Temporal execution and event ID rather than activity name.

Live bars stop at the last observation. A gap before a later attempt can include earlier execution, queueing and retry delay; it is shown as **unclassified** unless history supports a more specific classification. An activity can complete successfully while its returned report is blocked. The workflow's terminal outcome is shown separately.

The inspector shows retained values, not arbitrary Python locals. Recognized sensitive fields are masked (do not put secrets in workflow payloads), oversized values are marked as excerpts, and a retained JSON `null` is distinct from a missing value. Temporal history expiry leaves the saved run input and result available under **Details**. Workflows that declare a workspace also offer a **Map** based on the actual definition revision recorded by the worker. Use **Group by step** in Timings to collapse repeated invocations. Legacy runs and unmapped operations remain available without guessed associations.

### Authoring a configurable workspace

Declare literal `WORKSPACE = {"steps": [...]}` and `WORKSPACE_OVERRIDES = {}` in the workflow source. Each step has a stable `id`, `kind`, `title`, optional `parent`, and `after` dependencies. Fields explicitly exposed in `fields` have a type (`agent`, `string`, `integer`, `boolean`, `object`, or `array`) and optional bounds. Keep loops, guards, retries, effect policies, and validation in Python; the UI does not rewrite them.

Open `Workspace` once at the start of the workflow with the two declarations, the run inputs and `globals().get("__denkzeug_revision__")`. Use `ws.activity(step_id, ...)`, `ws.sleep(step_id, ...)`, and `ws.observe(step_id, input, output)` to record the portions worth inspecting. Wrap repeatable work with `with ws.iteration(index + 1)` to identify nested invocations. Read `ws.value(step_id, field, fallback)` at the point of use. A value can be a literal, a declared workflow input (including saved schedule inputs), or an earlier declared dependency’s recorded result. Missing or incompatible output bindings fail explicitly; do not depend on parallel or optional branch outputs that might not exist. An output reference reads the most recently completed invocation of its dependency, so prefer single-result dependencies when binding to a repeated step.

Desktop administrators can review a diff and publish these settings from **Definition → Steps**. Narrow layouts keep definition inspection read-only. Publishing edits only the overrides literal, checks the source revision against concurrent edits, and reloads workers; older runs keep their recorded snapshot. The workspace patch leaves legacy histories on their original command path. Use normal Temporal patching when separately changing the executable logic of an already instrumented workflow. Record only data suitable for workflow history.

## Schedules

**Workflow → Settings** lists the saved schedules. Add or edit a schedule to set its
recurrence, timezone and run inputs independently of the other schedules. The
workflow overview shows the earliest upcoming run across unpaused schedules.

The workflow API exposes `schedules` on detail and list responses (saved inputs
are included only on detail). `POST /api/workflows/{name}/schedules` adds a new
schedule; `PUT` and `DELETE` on `/api/workflows/{name}/schedules/{schedule_id}`
change or remove a specific entry. Existing schedules keep their IDs. The legacy
singular `schedule` field and `/schedule` endpoints still refer only to the
legacy default schedule, not the whole collection.

## Disable and schedule synchronization

**Disable** blocks new manual, agent and webhook starts and pauses all of the workflow's
managed Temporal schedules. It does **not** cancel executions already started,
reverse external writes, or stop a linked agent task. Inspect/cancel the exact
run when that is required. New schedule creation/replacement is refused while
disabled. Starts, schedule replacement and control changes are serialized by
workflow within the supported single backend process.

The desired disabled flag is saved before contacting Temporal. A successful
settings response confirms schedule synchronization (or that no schedule exists).
If Temporal is unavailable, the endpoint returns **503** with
`schedule_sync_pending: true` and the saved settings. Manual/webhook starts remain
blocked, but Temporal may still fire a schedule until it can be paused.
The workflow UI shows the error and **Retry sync**, which retries the saved intent
rather than toggling it back. Background reconciliation retries after recovery
and backend restarts, including flags saved by older installations.

Pauses owned by Disable carry a fixed marker in Temporal's schedule note, retaining
the original note. Enable releases only that owned pause. An already operator-paused
schedule stays paused after Disable/Enable. Updates preserve recurrence, timezone,
input, policy and execution timeout; they do not delete/recreate the schedule.
No claim is made that an execution racing an already-issued Temporal start is
cancelled. Do not treat a failed synchronization response as proof that unattended
work has stopped.

## Workflow runs in Chat

Manual starts open the workflow conversation, and scheduled and webhook starts
appear in the same Chat list with the regular running indicator. The workflow's
**One chat** or **A chat per run** setting chooses the destination at start.
Changing it does not move an in-flight run. Automatic self-healing and its retry
stay in the original conversation. Repair chats are linked only when the run
and repair have the same owner.

Each execution has one inline activity entry. Agent calls and repairs update in
place, with links to the original turns, attempt history and run graph. The entry
stays expanded while running and opens on failure. On success it collapses and
shows the Markdown or MCP App result immediately below, including the Markdown
fallback for apps. The parent composer waits until the active run, repair and
result delivery finish. Follow-ups are ordinary chat turns, not workflow runs.

Workflows may optionally emit a draft through the existing `emit_event` activity:

```python
await workflow.execute_activity(
    "emit_event",
    {"kind": "workflow.progress", "payload": {"markdown": "Checked 18 issues so far."}},
    start_to_close_timeout=timedelta(seconds=30),
)
```

Send the entire latest draft each time (up to 16,000 characters), not a token
or delta. It is viewable during the attempt and is not added to agent context.
The workflow still returns its final Markdown or MCP App result as usual. Full
agent text and execution traces stay in the linked chat or run history.

Successful silent runs do not post a result or mark the conversation unread.
Their temporary activity is removed; when a silent success follows a visible
failure, the retry's completion still closes out the existing entry. Saved agent
conversations are kept.

## Durable result outbox

Completion and delivery are separate obligations. One SQLite transaction seals
the run's terminal status/result and creates a `run_deliveries` record:

- `pending`: the saved result still needs a chat reply;
- `delivered`: its chat/message and context inbox were committed;
- `skipped`: a successful silent/no-result outcome needs no reply.

A separate background loop retries pending deliveries with persisted, bounded
backoff. Delivery retries do not query Temporal for the saved result and never
rerun a workflow, model or external tool. A transient failure fetching a closed
run's result is retried rather than sealed as an empty successful result. Explicit
termination uses the same durable completion path.

Inserting the reply in the pinned chat, adding its native-context inbox entry,
and marking delivery complete are one transaction. For older runs without a
pinned chat, the transaction also selects or creates the destination. Duplicate observers/retries cannot create duplicate chats or
messages. The first sealed result is immutable to later completion observers.
Delivered tombstones survive chat deletion, so late retries do not resurrect a
conversation. Successful `notify: false` runs remain silent; failures are never
suppressed by that field.

This additive migration does **not** enqueue old terminal runs or replay historical
notifications. It protects completions recorded by the upgraded backend. Existing
pending/running work uses normal recovery; no workflow source is rewritten.

## Workflow results in native chat context

A workflow reply is visible immediately in the chat's SQL/UI projection. A durable
`chat_context_messages` inbox also retains its immutable source identity. At the
next standalone chat turn, the backend sends a bounded batch of pending messages
to the runner. **Only the runner**, while holding the existing session lock and
before spawning Pi, appends them using public `SessionManager` custom-message APIs.
The backend never writes into a session owned by a running agent.

Each entry explicitly identifies automation, workflow/run/trigger provenance and
result data—not a new human instruction or a fabricated assistant/tool exchange.
Fresh legacy imports exclude these inbox messages to avoid importing them twice.
The runner acknowledges only after native state is synced; the backend accepts
only IDs supplied to that turn in that chat. Old/custom images without the new
acknowledgement leave the messages pending instead of losing them.

A lost acknowledgement can safely be retried. Deduplication examines raw native
entries, not just the compacted projection, so summarized results are not injected
again. Large results retain their full native evidence and get append-only bounded
context excerpts with `chat_history` references. Batches contain at most 50 messages
and normally 256 KiB of source text (one individually oversized result is admitted
alone); additional messages remain pending. A chat branch copies inbox state and
source identities with its independent native session.

Results arriving while an agent is running wait for a later safe turn boundary.
Queued follow-ups are not text-only steered past pending context. Delivery itself
does not start a model call. Historical SQL-only workflow messages from before
this integration are not blindly reimported into already-compacted sessions.

## Verification

- Backend lifecycle tests inject failures between completion/outbox and
  chat/message/inbox commits; exercise retry, restart, silent outcomes, deletion,
  native acknowledgements, branch identities and pending-context steering fences.
- Real Pi RPC tests verify that the next provider request actually contains the
  delivered result/provenance, and a lost acknowledgement does not duplicate it.
- The opt-in local Temporal test verifies real schedule state updates and that
  action counts remain unchanged while disabled.
- Staging runs `python3 -m scripts.check_workflow_lifecycle`: a UUID-owned, pure
  Python workflow verifies Disable/Enable, rejected starts/schedule replacement,
  preserved inputs/timezone and a completed run's attributed chat delivery. It
  calls no model or external tool, refuses production and removes its own resources.

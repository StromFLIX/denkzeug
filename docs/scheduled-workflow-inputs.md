# Scheduled workflow inputs

Saving a schedule makes the saving administrator its owner. Denkzeug validates the
saved inputs then, but saving is not a permanent grant. When a scheduled run starts,
Denkzeug checks that the account is still active and can still use the workflow and
any agents or private chats selected in its `x_resource` fields. Even administrators
cannot select another account's private chat. A denied run fails before running the
workflow; queued and retried activities are also checked before dispatch. Restore
access or edit the schedule and choose accessible resources. Saving an edit uses
the editing administrator's account, not the previous owner's access.

Older schedules without an owner still work with ordinary inputs. Re-save or remove
them before publishing a workflow revision that adds resource fields. Denkzeug does
not infer ownership from the workflow author or fall back to another administrator.

## Schedule tools and migration

Schedule management lives in the **workflows** MCP group:
`workflows_list_workflow_schedules`, `workflows_create_workflow_schedule`,
`workflows_update_workflow_schedule`, and `workflows_delete_workflow_schedule`.
These tools require a live account capability and a workspace administrator.
The default first-party chat selection includes list, create and update; enable
delete explicitly if needed. Create and update take a structured `body` using
`frequency` (hourly, daily, weekly, or monthly), schedule-specific time fields,
an IANA `timezone`, and optional workflow `input`.

Start by listing schedules. To change one, update the returned ID and pass the
saved inputs you want to keep. This includes legacy `schedule-<workflow>` IDs.
Create only to add a genuinely new schedule. If a create call times out or its
outcome is uncertain, check the list before trying again; creates are not idempotent.
Updating or deleting one ID does not change any other schedule.

The backend MCP schedule tools, including the legacy default upsert and removal,
are no longer exposed. Replace those tool names in explicit agent, chat and CLI
allowlists or workflow `mcp_call` steps. Do **not** substitute create for the old
default upsert: list and update the existing ID if present. No schedule data is
copied, renamed, recreated or removed by this change.

UI and HTTP clients can keep using the existing API. The singular
`POST /api/workflows/{name}/schedule` and `DELETE /api/workflows/{name}/schedule`
remain available but are deprecated. For new clients, use GET/POST on
`/api/workflows/{name}/schedules` and PUT/DELETE on
`/api/workflows/{name}/schedules/{schedule_id}`. API keys access those HTTP
routes directly with the corresponding workflow grant (`workflows:read` for
list, `workflows:schedule` for mutations) and administrator permissions.

## Runtime boundary

The backend puts authority in server-owned Temporal start metadata, not in the
workflow input. The worker asks the backend to validate the input and owner from
the exact execution's start event. New schedules and resource-input starts use a
separate task queue that older workers don't poll. The backup coordinator pauses
and drains this queue alongside the existing queues.

Workflow definitions are trusted deterministic orchestration, not a sandbox for
hostile code. Put external effects in activities. Revocation does not undo effects
an activity already began; it prevents later admissions.

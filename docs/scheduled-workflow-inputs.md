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

## Runtime boundary

The backend puts authority in server-owned Temporal start metadata, not in the
workflow input. The worker asks the backend to validate the input and owner from
the exact execution's start event. New schedules and resource-input starts use a
separate task queue that older workers don't poll. The backup coordinator pauses
and drains this queue alongside the existing queues.

Workflow definitions are trusted deterministic orchestration, not a sandbox for
hostile code. Put external effects in activities. Revocation does not undo effects
an activity already began; it prevents later admissions.

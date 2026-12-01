"""Replay-safe definition of the first-party nightly dream workflow."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy, SearchAttributeKey
from temporalio.exceptions import ApplicationError

WORKFLOW = "denkzeug.system.agent_dream"
ACTIVITY = "denkzeug.system.reflect_agent"
SCHEDULE_PREFIX = "denkzeug-system-dream-"
MANUAL_PREFIX = "denkzeug-system-dream-manual-"
_SCHEDULED_AT = SearchAttributeKey.for_datetime("TemporalScheduledStartTime")
_SCHEDULED_BY = SearchAttributeKey.for_keyword("TemporalScheduledById")


@workflow.defn(name=WORKFLOW)
class NightlyDream:
    @workflow.run
    async def run(self, agent_id: str, schedule_revision: int, manual_at: str | None = None) -> str:
        if manual_at is not None:
            if not workflow.info().workflow_id.startswith(f"{MANUAL_PREFIX}{agent_id}-"):
                raise ApplicationError("Manual dreaming must be started by Denkzeug", non_retryable=True)
            activity_args: list[object] = [agent_id, schedule_revision, manual_at, True]
        else:
            attributes = workflow.info().typed_search_attributes
            scheduled_at = attributes.get(_SCHEDULED_AT)
            if scheduled_at is None or attributes.get(_SCHEDULED_BY) != SCHEDULE_PREFIX + agent_id:
                raise ApplicationError("Dreaming must be started by its system schedule", non_retryable=True)
            activity_args = [agent_id, schedule_revision, scheduled_at.isoformat()]
        return str(
            await workflow.execute_activity(
                ACTIVITY,
                args=activity_args,
                result_type=str,
                start_to_close_timeout=timedelta(seconds=120),
                schedule_to_close_timeout=timedelta(minutes=12),
                retry_policy=RetryPolicy(initial_interval=timedelta(seconds=20), maximum_attempts=3),
            )
        )

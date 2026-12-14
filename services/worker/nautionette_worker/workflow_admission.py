"""Run input admission before dispatching scheduled or resource workflow code."""

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import httpx
from nautionette.workflow_authority import ADMISSION_ACTIVITY, ADMISSION_DENIED, SCHEDULED_BY
from temporalio import activity, workflow
from temporalio.common import RetryPolicy, SearchAttributeKey
from temporalio.exceptions import ActivityError, ApplicationError
from temporalio.worker import (
    ActivityInboundInterceptor,
    ExecuteActivityInput,
    ExecuteWorkflowInput,
    HandleQueryInput,
    HandleSignalInput,
    HandleUpdateInput,
    Interceptor,
    WorkflowInboundInterceptor,
    WorkflowInterceptorClassInput,
)

from .activities import BACKEND_URL, _headers

_SCHEDULE_KEY = SearchAttributeKey.for_keyword(SCHEDULED_BY)
_PATCH = "denkzeug-input-authority-v1"
_GENERIC_DENIAL = "Workflow input access could not be verified. Check the owner and selected inputs."


@activity.defn(name=ADMISSION_ACTIVITY)
async def authorize_inputs(references: dict[str, str]) -> None:
    await _authorize(references)


async def _authorize(references: dict[str, str]) -> None:
    info = activity.info()
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(
            f"{BACKEND_URL}/internal/runs/authorize-inputs",
            json={
                "workflow_id": info.workflow_id,
                "run_id": info.workflow_run_id,
                "workflow": info.workflow_type,
                "references": references,
            },
            headers=_headers(),
        )
    if 400 <= response.status_code < 500 and response.status_code not in (408, 429):
        detail = response.json().get("detail") if response.status_code in (400, 403, 409) else None
        if isinstance(detail, dict):
            detail = "A saved input is no longer valid or accessible. Review the selected inputs."
        raise ApplicationError(
            detail if isinstance(detail, str) else _GENERIC_DENIAL,
            type=ADMISSION_DENIED,
            non_retryable=True,
        )
    response.raise_for_status()
    if response.json() != {"ok": True}:
        raise ApplicationError(_GENERIC_DENIAL, type=ADMISSION_DENIED, non_retryable=True)


class InputAdmission(Interceptor):
    def __init__(self, references: Mapping[str, dict[str, str]], *, guarded: bool = False) -> None:
        self.references = references
        self.guarded = guarded

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        references, guarded = self.references, self.guarded

        class InboundActivity(ActivityInboundInterceptor):
            async def execute_activity(self, input: ExecuteActivityInput) -> Any:
                info = activity.info()
                fields = references.get(info.workflow_type or "", {})
                if info.activity_type != ADMISSION_ACTIVITY and (guarded or fields):
                    # An activity may be queued or retried long after the workflow was
                    # admitted. Recheck before dispatch, including custom/local activities.
                    await _authorize(fields)
                return await super().execute_activity(input)

        return InboundActivity(next)

    def workflow_interceptor_class(
        self, input: WorkflowInterceptorClassInput
    ) -> type[WorkflowInboundInterceptor]:
        references, guarded = self.references, self.guarded

        class Inbound(WorkflowInboundInterceptor):
            _admitted = False

            def _needs_gate(self) -> bool:
                info = workflow.info()
                return guarded or bool(
                    references.get(info.workflow_type)
                    or info.typed_search_attributes.get(_SCHEDULE_KEY)
                    or info.search_attributes.get(SCHEDULED_BY)
                )

            async def execute_workflow(self, input: ExecuteWorkflowInput) -> Any:
                if self._needs_gate() and (guarded or workflow.patched(_PATCH)):
                    try:
                        await workflow.execute_activity(
                            ADMISSION_ACTIVITY,
                            references.get(workflow.info().workflow_type, {}),
                            start_to_close_timeout=timedelta(seconds=15),
                            schedule_to_close_timeout=timedelta(minutes=1),
                            retry_policy=RetryPolicy(maximum_attempts=3),
                        )
                    except ActivityError as exc:
                        cause = exc.cause
                        detail = (
                            cause.message
                            if isinstance(cause, ApplicationError) and cause.type == ADMISSION_DENIED
                            else _GENERIC_DENIAL
                        )
                        raise ApplicationError(detail, type=ADMISSION_DENIED, non_retryable=True) from None
                self._admitted = True
                return await super().execute_workflow(input)

            async def handle_signal(self, input: HandleSignalInput) -> None:
                if self._needs_gate():
                    await workflow.wait_condition(lambda: self._admitted)
                await super().handle_signal(input)

            def _require_admitted(self) -> None:
                if self._needs_gate() and not self._admitted:
                    raise ApplicationError("Workflow input authorization is pending.", non_retryable=True)

            async def handle_query(self, input: HandleQueryInput) -> Any:
                self._require_admitted()
                return await super().handle_query(input)

            def handle_update_validator(self, input: HandleUpdateInput) -> None:
                self._require_admitted()
                super().handle_update_validator(input)

            async def handle_update_handler(self, input: HandleUpdateInput) -> Any:
                if self._needs_gate():
                    await workflow.wait_condition(lambda: self._admitted)
                return await super().handle_update_handler(input)

        return Inbound

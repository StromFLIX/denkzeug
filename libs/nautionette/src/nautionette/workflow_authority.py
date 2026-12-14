"""Shared runtime protocol; these fields are never supplied by a public input form."""

from typing import Any

OWNER_MEMO = "denkzeug.input_owner"
SCHEDULED_BY = "TemporalScheduledById"
ADMISSION_ACTIVITY = "denkzeug.authorize_workflow_inputs"
ADMISSION_DENIED = "WorkflowInputAuthorizationDenied"


def guarded_queue(task_queue: str) -> str:
    # Old workers do not poll this queue. A rolling deployment must not run a
    # newly enabled resource schedule on a worker without the admission gate.
    return f"{task_queue}.guarded"


def resource_fields(schema: Any) -> dict[str, str]:
    if not isinstance(schema, dict):
        return {}
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        return {}
    return {
        key: field["x_resource"]["kind"]
        for key, field in properties.items()
        if isinstance(field, dict)
        and isinstance(field.get("x_resource"), dict)
        and field["x_resource"].get("kind") in ("agent", "chat")
    }

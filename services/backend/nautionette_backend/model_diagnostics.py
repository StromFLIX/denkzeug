"""Safe model-request diagnostics for external CLI turns."""

from typing import Annotated, Literal, NotRequired, cast

from opentelemetry.trace import format_trace_id, get_current_span
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from typing_extensions import TypedDict

Thinking = Literal["off", "none", "minimal", "low", "medium", "high", "xhigh", "max", "default"]
WireThinking = Thinking | Literal["enabled", "disabled", "adaptive"]
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$", max_length=64)]
FieldPath = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z][a-zA-Z0-9_.\[\]]*$", max_length=128)]
HttpStatus = Annotated[int, Field(strict=True, ge=100, le=599)]
Stage = Literal["provider", "gateway", "stream"]


class ProviderDiagnostic(BaseModel):
    provider: Identifier | None = None
    api: Identifier | None = None
    upstream_status: HttpStatus | None = None
    effective_thinking: WireThinking | None = None
    code: Identifier | None = None
    field: FieldPath | None = None


class ModelDiagnostic(TypedDict):
    id: str
    stage: Stage
    model: str
    requested_thinking: Thinking
    tools_started: bool
    trace_id: NotRequired[str]
    provider: NotRequired[str]
    api: NotRequired[str]
    upstream_status: NotRequired[int]
    gateway_status: NotRequired[int]
    effective_thinking: NotRequired[WireThinking]
    code: NotRequired[str]
    field: NotRequired[str]


def diagnostic(
    turn_id: str,
    model: str,
    requested: object,
    stage: Stage,
    tools_started: bool,
    *,
    provider: object = None,
    gateway_status: int | None = None,
) -> ModelDiagnostic:
    # The turn ID is durable and directly usable with session inspection, even
    # when tracing is disabled or the gateway request never leaves the backend.
    thinking: Thinking = "default"
    if requested in ("off", "none", "minimal", "low", "medium", "high", "xhigh", "max"):
        thinking = cast("Thinking", requested)
    result: ModelDiagnostic = {
        "id": turn_id,
        "stage": stage,
        "model": model,
        "requested_thinking": thinking,
        "tools_started": tools_started,
    }
    span = get_current_span()
    context = span.get_span_context()
    if context.is_valid:
        result["trace_id"] = format_trace_id(context.trace_id)
        span.set_attribute("denkzeug.diagnostic.id", turn_id)
    if gateway_status is not None:
        result["gateway_status"] = gateway_status
    if provider is not None:
        try:
            info = ProviderDiagnostic.model_validate(provider)
        except ValidationError:
            return result
        if info.provider is not None:
            result["provider"] = info.provider
        if info.api is not None:
            result["api"] = info.api
        if info.upstream_status is not None:
            result["upstream_status"] = info.upstream_status
        if info.effective_thinking is not None:
            result["effective_thinking"] = info.effective_thinking
        if info.code is not None:
            result["code"] = info.code
        if info.field is not None:
            result["field"] = info.field
    return result


def failure_text(record: ModelDiagnostic) -> str:
    stage = record["stage"]
    status = record.get("upstream_status")
    code = record.get("code")
    detail = " ".join(part for part in (f"HTTP {status}" if status and status >= 400 else None, code) if part)
    model = record["model"]
    if stage == "provider":
        if status in {400, 422}:
            headline = f"The provider rejected the request for {model}"
            hint = "Try a different model."
        else:
            headline = f"The provider could not complete the request for {model}"
            hint = "Try again or choose a different model."
    elif stage == "gateway":
        headline = f"Could not open a model stream for {model}"
        hint = "Try again."
    else:
        headline = f"The model stream for {model} ended before completion"
        hint = "Try again."
    field = record.get("field")
    return (
        headline
        + (f" ({detail})" if detail else "")
        + ". "
        + (f"Rejected field: {field}. " if field else "")
        + (
            "Tools ran in this turn; check completed work before retrying. "
            if record["tools_started"]
            else "No tools ran. "
        )
        + hint
    )

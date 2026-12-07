"""Private MCP transports; agents use local wrappers that inject the capability."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from .. import subagents
from ..reasoning import InheritedEffort, ReasoningEffort
from ..schemas import SubagentLimits, SubagentListResponse, SubagentSummary
from ..security import require_user

router = APIRouter(dependencies=[Depends(require_user)])


class Capability(BaseModel):
    model_config = ConfigDict(extra="forbid")
    grant: Annotated[str, Field(min_length=32, max_length=128)]


ToolName = Annotated[str, Field(min_length=1, max_length=256)]


class AgentCall(Capability):
    request_id: Annotated[str, Field(min_length=1, max_length=256)]
    agent_id: Annotated[str, Field(min_length=1, max_length=64)]
    text: Annotated[str, Field(min_length=1, max_length=32000)]
    chat_id: str | None = None
    model: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    reasoning_effort: Annotated[
        ReasoningEffort | None,
        Field(
            description=(
                "Turn-only effort advertised by the selected model. Omit to keep the target chat's effort "
                "unless switching models; null uses provider default."
            ),
        ),
    ] = None
    tools: Annotated[list[ToolName], Field(max_length=2000)] | None = None


class AgentWait(Capability):
    call_id: Annotated[str, Field(min_length=1, max_length=64)]
    timeout_seconds: Annotated[int, Field(ge=0, le=20)] = 20


class ListSubagents(Capability):
    compact: bool = True


@router.post("/api/subagents/list")
async def list_callable_agents(body: ListSubagents) -> SubagentListResponse:
    """Private turn-scoped transport for list_subagents."""
    _, _, job = subagents.caller(body.grant, "list_subagents")
    return SubagentListResponse(
        agents=[
            SubagentSummary(
                id=agent["id"],
                name=agent["name"],
                description=agent["description"][:239] + "…"
                if body.compact and len(agent["description"]) > 240
                else agent["description"],
            )
            for agent in subagents.available(job)
        ],
        limits=SubagentLimits.model_validate({key: subagents.runtime(key) for key in subagents.LIMIT_KEYS}),
    )


@router.post("/api/subagents/call")
async def call_subagent(body: AgentCall) -> dict[str, Any]:
    """Private idempotent transport for call_subagent."""
    return await subagents.start(
        body.grant,
        body.request_id,
        body.agent_id,
        body.text,
        body.chat_id,
        model=body.model,
        reasoning_effort=(
            body.reasoning_effort if "reasoning_effort" in body.model_fields_set else InheritedEffort.INHERIT
        ),
        tools=body.tools,
    )


@router.post("/api/subagents/wait")
async def wait_for_subagent(body: AgentWait) -> dict[str, Any]:
    """Private bounded long-poll transport for wait_for_subagent."""
    return await subagents.wait(body.grant, body.call_id, body.timeout_seconds)

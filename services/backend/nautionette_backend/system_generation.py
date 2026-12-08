"""Resolve tool-free system profiles for their built-in tasks, never for interactive chats."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from . import agent_profiles, model_tiers
from .reasoning import ReasoningEffort
from .system_agent_definitions import SYSTEM_AGENTS


@dataclass(frozen=True, slots=True)
class SystemGeneration:
    instructions: str
    model: str
    model_overridden: bool
    reasoning_effort: ReasoningEffort | None

    async def candidates(
        self, *, discover_inherited_model: bool = True
    ) -> list[model_tiers.GenerationCandidate]:
        if (
            not self.model_overridden
            and not discover_inherited_model
            and not model_tiers.is_tier_selection(self.model)
        ):
            # Preserve the title writer's fast path for a chat's concrete model.
            return [(self.model, None, None)]
        resolved = await model_tiers.resolve_selection(self.model)
        return model_tiers.generation_candidates(resolved, reasoning_effort=self.reasoning_effort)


def for_task(agent_id: str, inherited_model: str) -> SystemGeneration:
    definition = SYSTEM_AGENTS[agent_id]
    if definition.model_source is None:
        raise ValueError("This system agent does not use tool-free generation")
    config = agent_profiles.get_agent(agent_id)["config"]
    model = config.get("model")
    return SystemGeneration(
        instructions=config.get("system_prompt") or definition.instructions,
        model=model or inherited_model,
        model_overridden=bool(model),
        reasoning_effort=cast(ReasoningEffort | None, config.get("reasoning_effort")) if model else None,
    )

"""Replay-safe instrumentation for Python workflows that opt into the workspace."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

ACTIVITY = "denkzeug_workspace_snapshot"
PATCH = "denkzeug-workspace-v1"


def value_matches(value: object, kind: str) -> bool:
    return {
        "string": lambda: isinstance(value, str),
        "agent": lambda: isinstance(value, str) and bool(value),
        "integer": lambda: type(value) is int,
        "boolean": lambda: type(value) is bool,
        "object": lambda: isinstance(value, dict),
        "array": lambda: isinstance(value, list),
    }.get(kind, lambda: False)()


def field_matches(value: Any, spec: dict[str, Any]) -> bool:
    if not value_matches(value, spec["type"]):
        return False
    if type(value) is int:
        return bool(
            (spec.get("minimum") if spec.get("minimum") is not None else value)
            <= value
            <= (spec.get("maximum") if spec.get("maximum") is not None else value)
        )
    return not isinstance(value, str) or len(value) <= spec.get("max_length", 20000)


class Workspace:
    def __init__(self, snapshot: dict[str, Any] | None, inputs: dict[str, Any]) -> None:
        self.snapshot = snapshot
        self.inputs = inputs
        self.counts: dict[str, int] = defaultdict(int)
        self.results: dict[str, Any] = {}
        self.phase: ContextVar[str | None] = ContextVar("workspace_phase", default=None)
        self.iterations: ContextVar[tuple[int, ...]] = ContextVar("workspace_iterations", default=())

    @contextmanager
    def iteration(self, number: int) -> Generator[None]:
        """Attach a one-based loop index to nested recorded operations."""
        path = (*self.iterations.get(), number)
        if len(path) > 6 or type(number) is not int or not 1 <= number <= 999999:
            raise ValueError("Invalid workspace iteration index")
        token = self.iterations.set(path)
        try:
            yield
        finally:
            self.iterations.reset(token)

    @contextmanager
    def within(self, step: str) -> Generator[None]:
        token = self.phase.set(step)
        try:
            yield
        finally:
            self.phase.reset(token)

    @property
    def current_step(self) -> str:
        return self.phase.get() or "unmapped"

    @classmethod
    async def open(
        cls,
        definition: dict[str, Any],
        overrides: dict[str, Any],
        inputs: dict[str, Any],
        revision: str | None,
    ) -> Workspace:
        # On old histories the patch is absent and both command order and IDs stay unchanged.
        if not workflow.patched(PATCH):
            return cls(None, inputs)
        snapshot = await workflow.execute_activity(
            ACTIVITY,
            {"definition": definition, "overrides": overrides, "revision": revision},
            activity_id="dz-workspace-v1",
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        # Read the result recorded at admission, not the currently deployed overrides.
        return cls(snapshot, inputs)

    def value(self, step: str, key: str, fallback: Any) -> Any:
        if not self.snapshot:
            return fallback
        binding = self.snapshot["overrides"].get(step, {}).get(key)
        if binding is None:
            return fallback
        source = binding["source"]
        try:
            if source == "literal":
                value = binding["value"]
            elif source == "input":
                value = self.inputs.get(binding["key"], fallback)
            else:
                value = self.results[binding["step"]]
                for part in binding.get("path", []):
                    value = value[part]
            spec = next(item for item in self.snapshot["definition"]["steps"] if item["id"] == step)
            if field_matches(value, spec["fields"][key]):
                return value
        except (KeyError, StopIteration, TypeError):
            pass
        raise ApplicationError(f"Configured value unavailable or invalid: {step}.{key}", non_retryable=True)

    async def activity(self, step: str, name: str, payload: Any, **options: Any) -> Any:
        if self.snapshot:
            self.counts[step] += 1
            suffix = "".join(f":{item}" for item in self.iterations.get())
            options["activity_id"] = f"dz:{step}:{self.counts[step]}{suffix}"
        result = await workflow.execute_activity(name, payload, **options)
        if self.snapshot:
            self.results[step] = result
        return result

    async def sleep(self, step: str, seconds: float) -> None:
        if not self.snapshot:
            await workflow.sleep(seconds)
            return
        self.counts[step] += 1
        suffix = "".join(f":{item}" for item in self.iterations.get())
        await workflow.sleep(seconds, summary=f"dz:{step}:{self.counts[step]}{suffix}")

    async def observe(self, step: str, inputs: Any, output: Any) -> Any:
        """Optional explicit evidence for a Python decision or transformation."""
        if self.snapshot:
            await self.activity(
                step,
                ACTIVITY,
                {"input": inputs, "output": output, "observation": True},
                start_to_close_timeout=timedelta(seconds=30),
            )
            self.results[step] = output
        return output

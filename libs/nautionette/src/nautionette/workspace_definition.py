"""Validate and update explicit workflow workspace declarations without executing Python."""

from __future__ import annotations

import ast
import hashlib
import json
import pprint
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, model_validator

from .workspace import field_matches

StepID = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,47}$")]
Kind = Literal["activity", "agent", "decision", "transform", "group", "timer", "child"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Setting(StrictModel):
    type: Literal["string", "agent", "integer", "boolean", "object", "array"]
    title: str = Field(min_length=1, max_length=90)
    description: str = Field(default="", max_length=500)
    minimum: int | None = None
    maximum: int | None = None
    max_length: int = Field(default=20000, ge=1, le=40000)
    default: JsonValue = None


class BranchCondition(StrictModel):
    decision: StepID
    equals: str = Field(max_length=90)


class Step(StrictModel):
    id: StepID
    title: str = Field(min_length=1, max_length=90)
    kind: Kind
    parent: StepID | None = None
    after: list[StepID] = Field(default_factory=list, max_length=24)
    branch: str = Field(default="", max_length=90)
    when: BranchCondition | None = None
    fields: dict[StepID, Setting] = Field(default_factory=dict, max_length=16)


class Definition(StrictModel):
    steps: list[Step] = Field(min_length=1, max_length=150)

    @model_validator(mode="after")
    def ordered(self) -> Definition:
        seen: set[str] = set()
        decisions: set[str] = set()
        groups: set[str] = set()
        for step in self.steps:
            if step.id in seen or any(dep not in seen for dep in step.after):
                raise ValueError(f"{step.id}: IDs must be unique and dependencies must precede the step")
            if step.parent and step.parent not in groups:
                raise ValueError(f"{step.id}: parent must be a preceding group")
            if step.when and step.when.decision not in decisions:
                raise ValueError(f"{step.id}: branch condition must refer to a preceding decision")
            if step.kind == "decision":
                decisions.add(step.id)
            if step.kind == "group":
                groups.add(step.id)
            seen.add(step.id)
        return self


class LiteralBinding(StrictModel):
    source: Literal["literal"]
    value: JsonValue


class InputBinding(StrictModel):
    source: Literal["input"]
    key: str = Field(min_length=1, max_length=100)


class OutputBinding(StrictModel):
    source: Literal["output"]
    step: StepID
    path: list[str | int] = Field(default_factory=list, max_length=16)


Binding = Annotated[LiteralBinding | InputBinding | OutputBinding, Field(discriminator="source")]


class Bindings(StrictModel):
    values: dict[StepID, dict[StepID, Binding]] = Field(default_factory=dict, max_length=150)


def revision(source: str) -> str:
    return hashlib.sha256(source.encode()).hexdigest()


def _assignments(source: str) -> dict[str, ast.expr]:
    found: dict[str, ast.expr] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in {"WORKSPACE", "WORKSPACE_OVERRIDES"}:
                    if len(node.targets) != 1 or target.id in found:
                        raise ValueError(f"Declare {target.id} exactly once as a single literal assignment")
                    found[target.id] = node.value
    return found


def validate_bindings(definition: Definition, bindings: Bindings, inputs: dict[str, JsonValue]) -> None:
    steps = {step.id: step for step in definition.steps}
    ancestors: dict[str, set[str]] = {}
    for step in definition.steps:
        ancestors[step.id] = set(step.after).union(*(ancestors[dep] for dep in step.after))
    types = {"agent": "string"}
    for step_id, fields in bindings.values.items():
        for key, binding in fields.items():
            step = steps.get(step_id)
            spec = step.fields.get(key) if step else None
            if spec is None:
                raise ValueError(f"{step_id}.{key} is not exposed for editing")
            if isinstance(binding, LiteralBinding) and not field_matches(
                binding.value, spec.model_dump(exclude_none=True)
            ):
                raise ValueError(f"{step_id}.{key}: invalid literal value for {spec.type}")
            if isinstance(binding, InputBinding):
                schema = inputs.get(binding.key)
                if not isinstance(schema, dict) or schema.get("type") != types.get(spec.type, spec.type):
                    raise ValueError(f"{step_id}.{key}: select a workflow input of type {spec.type}")
            if isinstance(binding, OutputBinding) and binding.step not in ancestors[step_id]:
                raise ValueError(f"{step_id}.{key}: select an explicitly preceding dependency")
    if len(bindings.model_dump_json().encode()) > 80_000:
        raise ValueError("Workspace overrides exceed 80 KB")


def read_workspace(source: str, inputs: dict[str, JsonValue]) -> tuple[Definition, Bindings] | None:
    found = _assignments(source)
    if "WORKSPACE" not in found:
        if found:
            raise ValueError("WORKSPACE_OVERRIDES requires WORKSPACE")
        return None
    if "WORKSPACE_OVERRIDES" not in found:
        raise ValueError("Declare WORKSPACE_OVERRIDES = {} to enable configuration")
    raw = ast.literal_eval(found["WORKSPACE"])
    if len(json.dumps(raw).encode()) > 80_000:
        raise ValueError("Workspace definition exceeds 80 KB")
    definition = Definition.model_validate(raw)
    bindings = Bindings.model_validate({"values": ast.literal_eval(found["WORKSPACE_OVERRIDES"])})
    validate_bindings(definition, bindings, inputs)
    return definition, bindings


def replace_overrides(source: str, bindings: Bindings) -> str:
    node = _assignments(source)["WORKSPACE_OVERRIDES"]
    assert node.end_lineno is not None and node.end_col_offset is not None
    lines = source.encode().splitlines(keepends=True)
    before = b"".join(lines[: node.lineno - 1]) + lines[node.lineno - 1][: node.col_offset]
    after = lines[node.end_lineno - 1][node.end_col_offset :] + b"".join(lines[node.end_lineno :])
    literal = pprint.pformat(bindings.model_dump()["values"], sort_dicts=True, width=100).encode()
    return (before + literal + after).decode()


def activity_identity(activity_id: object) -> tuple[str, int, list[int]] | None:
    match = re.fullmatch(
        r"dz:([a-z][a-z0-9_-]{0,47}):([1-9][0-9]{0,9})((?::[1-9][0-9]{0,5}){0,6})", str(activity_id)
    )
    if match is None:
        return None
    step = match.group(1)
    return (
        (step, int(match.group(2)), [int(part) for part in match.group(3).split(":") if part])
        if isinstance(step, str)
        else None
    )

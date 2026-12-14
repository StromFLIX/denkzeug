"""Structured schedule inputs shared by HTTP and workflow MCP discovery."""

from __future__ import annotations

from datetime import time
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

Weekday = Literal[
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
]


class _ScheduleBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timezone: str = Field(description="IANA timezone used for local clock times, for example Europe/Berlin.")
    input: dict[str, Any] = Field(
        default_factory=dict, description="Workflow input saved with every scheduled run."
    )

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        value = value.strip()
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("timezone must be a valid IANA timezone, such as Europe/Berlin") from exc
        return value


class HourlySchedule(_ScheduleBase):
    frequency: Literal["hourly"]
    minute: int = Field(default=0, ge=0, le=59, description="Minute after each hour when the workflow runs.")


class DailySchedule(_ScheduleBase):
    frequency: Literal["daily"]
    at: time = Field(description="Local time of day in HH:MM format.")


class WeeklySchedule(_ScheduleBase):
    frequency: Literal["weekly"]
    at: time = Field(description="Local time of day in HH:MM format.")
    days: list[Weekday] = Field(min_length=1, description="Days of the week when the workflow runs.")


class MonthlySchedule(_ScheduleBase):
    frequency: Literal["monthly"]
    at: time = Field(description="Local time of day in HH:MM format.")
    day: int = Field(ge=1, le=31, description="Day of the month when the workflow runs.")


ScheduleRequest = Annotated[
    HourlySchedule | DailySchedule | WeeklySchedule | MonthlySchedule,
    Field(discriminator="frequency"),
]

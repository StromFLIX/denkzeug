"""Per-account CLI access and defaults. Existing accounts retain their prior behavior."""

from __future__ import annotations

import sqlite3

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .db import db


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, strict=True)
    default_agent_id: str | None = Field(default=None, max_length=128)
    browser_prompts: bool = Field(default=True, strict=True)
    share_tool_details: bool = Field(default=True, strict=True)


class PreferencesUpdate(Preferences):
    enabled: bool = Field(strict=True)
    default_agent_id: str | None = Field(max_length=128)
    browser_prompts: bool = Field(strict=True)
    share_tool_details: bool = Field(strict=True)


def enabled(user_id: str, conn: sqlite3.Connection | None = None) -> bool:
    sql = "SELECT 1 FROM cli_preferences WHERE user_id=? AND enabled=0"
    row = db.one(sql, (user_id,)) if conn is None else conn.execute(sql, (user_id,)).fetchone()
    return row is None


def require_enabled(user_id: str, conn: sqlite3.Connection | None = None) -> None:
    if not enabled(user_id, conn):
        raise HTTPException(
            403, "CLI access is disabled for this account. Enable it in Settings → CLI access."
        )


def get(user_id: str) -> Preferences:
    row = db.one(
        "SELECT enabled,default_agent_id,browser_prompts,share_tool_details "
        "FROM cli_preferences WHERE user_id=?",
        (user_id,),
    )
    if row is None:
        return Preferences()
    return Preferences(
        enabled=bool(row["enabled"]),
        default_agent_id=row["default_agent_id"],
        browser_prompts=bool(row["browser_prompts"]),
        share_tool_details=bool(row["share_tool_details"]),
    )

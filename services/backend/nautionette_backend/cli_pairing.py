"""One-time CLI pairing. The browser code cannot redeem the terminal's credential."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from . import api_keys, cli_preferences, cli_tools
from .api_policy import CLI_TOOL_GRANT_LIMIT, CLI_TOOL_NAME_LIMIT, SCOPES
from .auth_store import audit, digest, fail, secret, store, throttle
from .cli_sessions import Form
from .security import Principal, require_user

router = APIRouter(prefix="/api/cli/v1/device", tags=["CLI pairing"])
Browser = Annotated[Principal, Depends(require_user)]
ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
TTL = 600
INTERVAL = 5
SCOPES_REQUESTED = ("cli:connect", "cli:tools")


class Start(Form):
    name: str = Field(max_length=80)


class Code(Form):
    user_code: str = Field(min_length=8, max_length=12, pattern=r"^[A-Za-z0-9 -]+$")


ToolName = Annotated[str, Field(min_length=1, max_length=CLI_TOOL_NAME_LIMIT)]


class Decision(Code):
    approve: bool = Field(strict=True)
    tool_names: list[ToolName] = Field(max_length=CLI_TOOL_GRANT_LIMIT)


class Poll(Form):
    device_code: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")


class Permission(Form):
    scope: Literal["cli:connect", "cli:tools"]
    description: str


class PairingDetails(Form):
    name: str
    permissions: list[Permission]
    credential_days: int
    tools: list[cli_tools.ToolSummary]
    remote_tools_unavailable: bool = False


class Started(Form):
    user_code: str
    device_code: str
    expires_in: int
    interval: int


class PollResult(Form):
    status: Literal["pending", "approved", "denied"]
    key: str | None = None


def source(request: Request) -> str:
    return request.client.host if request.client else "local"


def normalized(code: str) -> str:
    return code.replace("-", "").replace(" ", "").upper()


def pending(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM cli_pairings WHERE code_hash=? AND state='pending' AND expires_at>?",
        (digest(normalized(code)), time.time()),
    ).fetchone()
    if row is None:
        fail(
            404, "invalid_device_code", "That code is invalid, expired, or already used. Check your terminal."
        )
    return cast(sqlite3.Row, row)


@router.post("/start")
def start(body: Start, request: Request) -> Started:
    throttle(f"cli-pairing-start:{source(request)}", 20, window=600)
    name = " ".join(body.name.split())
    name = "".join(c for c in name if c.isprintable()) or "Terminal"
    expiry = time.time() + TTL
    with store().transaction() as conn:
        conn.execute("DELETE FROM cli_pairings WHERE expires_at<=?", (time.time(),))
        if conn.execute("SELECT COUNT(*) FROM cli_pairings").fetchone()[0] >= 1000:
            raise HTTPException(429, "Too many active pairing requests. Try again in a few minutes.")
        while True:
            user_code = "".join(secrets.choice(ALPHABET) for _ in range(8))
            device_code = secret()
            row = conn.execute(
                "INSERT OR IGNORE INTO cli_pairings(device_hash,code_hash,name,expires_at) VALUES(?,?,?,?)",
                (digest(device_code), digest(user_code), name, expiry),
            )
            if row.rowcount:
                break
    return Started(
        user_code=f"{user_code[:4]}-{user_code[4:]}",
        device_code=device_code,
        expires_in=TTL,
        interval=INTERVAL,
    )


@router.post("/review")
async def review(body: Code, who: Browser, request: Request) -> PairingDetails:
    throttle(f"cli-pairing-review:{who.user_id}", 20, window=600)
    throttle(f"cli-pairing-review-ip:{source(request)}", 60, window=600)
    with store().transaction() as conn:
        cli_preferences.require_enabled(who.user_id, conn)
        row = pending(conn, body.user_code)
    tools, unavailable = await cli_tools.pairing_inventory(who)
    if len(tools) > CLI_TOOL_GRANT_LIMIT:
        fail(
            503,
            "too_many_device_tools",
            "Too many available tools to review for this device. Contact your administrator.",
        )
    with store().transaction() as conn:
        cli_preferences.require_enabled(who.user_id, conn)
        pending(conn, body.user_code)
    return PairingDetails(
        name=row["name"],
        permissions=[
            Permission(scope=scope, description=str(SCOPES[scope]["description"]))
            for scope in SCOPES_REQUESTED
        ],
        credential_days=api_keys.DEFAULT_DAYS,
        tools=tools,
        remote_tools_unavailable=unavailable,
    )


@router.post("/decide")
async def decide(body: Decision, who: Browser, request: Request) -> dict[str, bool]:
    throttle(f"cli-pairing-decide:{who.user_id}", 15, window=600)
    throttle(f"cli-pairing-decide-ip:{source(request)}", 60, window=600)
    requested: list[dict[str, str | list[str] | None]] = []
    if body.approve:
        with store().transaction() as conn:
            cli_preferences.require_enabled(who.user_id, conn)
            pending(conn, body.user_code)
        requested.append({"scope": "cli:connect", "resources": None})
        selected = set(body.tool_names)
        if selected:
            available, unavailable = await cli_tools.pairing_inventory(who, selected=selected)
            if selected.difference(tool["name"] for tool in available):
                fail(
                    409,
                    "device_tools_changed",
                    "Some selected tools couldn’t be loaded. Review your selection again."
                    if unavailable
                    else "Some selected tools are no longer available. Review your selection again.",
                )
            requested.append({"scope": "cli:tools", "resources": sorted(selected)})
        throttle(f"api-key-create:{who.user_id}", 30, window=3600)
    grants = api_keys.validate_grants(requested, who) if requested else []
    with store().transaction() as conn:
        row = pending(conn, body.user_code)
        if body.approve:
            cli_preferences.require_enabled(who.user_id, conn)
        state = "approved" if body.approve else "denied"
        conn.execute(
            "UPDATE cli_pairings SET state=?,session_id=?,user_id=?,role=?,grants=? WHERE device_hash=?",
            (state, who.session_id, who.user_id, who.role, json.dumps(grants), row["device_hash"]),
        )
        audit(conn, f"cli_pairing.{state}", who.user_id, who.user_id)
    return {"approved": body.approve}


@router.post("/token", response_model_exclude_none=True)
def token(body: Poll) -> PollResult:
    device_hash = digest(body.device_code)
    now = time.time()
    with store().transaction() as conn:
        row = conn.execute(
            "SELECT * FROM cli_pairings WHERE device_hash=? AND expires_at>?", (device_hash, now)
        ).fetchone()
        if row is None:
            fail(404, "pairing_expired", "The device code expired or was used. Run denkzeug again.")
        if row["poll_after"] > now:
            raise HTTPException(429, "Wait before polling again.", headers={"Retry-After": str(INTERVAL)})
        if row["state"] == "pending":
            conn.execute(
                "UPDATE cli_pairings SET poll_after=? WHERE device_hash=?", (now + INTERVAL, device_hash)
            )
            return PollResult(status="pending")
        conn.execute("DELETE FROM cli_pairings WHERE device_hash=?", (device_hash,))
        if row["state"] != "approved":
            return PollResult(status="denied")
        # A logout, account disablement, password reset or role change between
        # approval and redemption must not create a durable credential.
        valid = conn.execute(
            "SELECT 1 FROM auth_sessions s JOIN auth_users u ON u.id=s.user_id "
            "WHERE s.id=? AND s.user_id=? AND u.role=? AND u.status='active' AND u.must_change_password=0 "
            "AND s.revoked_at IS NULL AND s.expires_at>? AND s.access_expires_at>? AND s.last_seen_at>?",
            (row["session_id"], row["user_id"], row["role"], now, now, now - 86400),
        ).fetchone()
        grants = json.loads(row["grants"])
        if (
            not valid
            or not cli_preferences.enabled(row["user_id"], conn)
            or any(g["scope"] == "cli:tools" and g["resources"] is None for g in grants)
        ):
            # In-flight approvals from the old picker may still have wildcard grants.
            return PollResult(status="denied")
        device = api_keys.issue(
            Principal(row["user_id"], row["role"], row["session_id"]),
            f"CLI · {row['name']}",
            grants,
            conn=conn,
            validated=True,
        )
        return PollResult(status="approved", key=device["secret"])

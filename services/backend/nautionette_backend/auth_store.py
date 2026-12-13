"""Account schema and small cryptographic primitives; no service imports at import time.

Account data lives in the same transactional database as resource ownership. Raw
session, invitation and recovery secrets are never persisted here.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast

if TYPE_CHECKING:
    from .db import Database

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException
from nautionette.ids import new_id

PASSWORDS = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1)
# Bound memory under parallel sign-in/registration attacks (2 x 64 MiB).
_PASSWORD_SLOTS = threading.BoundedSemaphore(2)
# Equal-cost verification for unknown usernames. This is not an account password.
_DUMMY_HASH = PASSWORDS.hash(secrets.token_urlsafe(32))
_COMMON_PASSWORDS = frozenset(
    normalized
    for value in (Path(__file__).with_name("data") / "common-passwords.txt").read_text().splitlines()
    if (normalized := re.sub(r"[^a-z0-9]", "", value.casefold()))
)


def store() -> Database:
    from .db import db

    return db


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def secret() -> str:
    return secrets.token_urlsafe(32)


def identifier(prefix: str | None = None) -> str:
    return new_id(prefix) if prefix else uuid.uuid4().hex


def fail(status: int, code: str, message: str) -> NoReturn:
    raise HTTPException(status, detail={"code": code, "message": message})


def username(value: str) -> str:
    value = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", value):
        fail(422, "invalid_username", "Use 3–64 letters, numbers, dots, underscores or hyphens.")
    return value


def email(value: str) -> str:
    value = value.strip().lower()
    if len(value) > 254 or not re.fullmatch(
        r"[^\s@<>\x00-\x1f]+@[^\s@<>\x00-\x1f]+\.[^\s@<>\x00-\x1f]+", value
    ):
        fail(422, "invalid_email", "Enter a valid email address.")
    return value


def password_hash(password: str) -> str:
    if not 15 <= len(password) <= 1024 or len(password.encode()) > 4096:
        fail(422, "invalid_password", "Use a password between 15 and 1024 characters.")
    # Local-only checks: credentials are never sent to a breach-checking service.
    normalized = re.sub(r"[^a-z0-9]", "", password.lower())
    common = {"password", "password123", "password123456789", "123456789012345", "qwertyuiopasdfgh"}
    if (
        len(set(password)) < 5
        or normalized in common
        or normalized in _COMMON_PASSWORDS
        or any(password == password[:n] * (len(password) // n) for n in range(1, 5) if len(password) % n == 0)
    ):
        fail(422, "weak_password", "Choose a less predictable password or a long passphrase.")
    return rehash_verified_password(password)


def rehash_verified_password(password: str) -> str:
    """Only for an already verified credential; new credentials use password_hash."""
    with _PASSWORD_SLOTS:
        return PASSWORDS.hash(password)


def verify_password(encoded: str | None, password: str) -> bool:
    # Bound attacker-controlled Argon2 input before expensive processing.
    if len(password) > 1024 or len(password.encode()) > 4096:
        return False
    try:
        with _PASSWORD_SLOTS:
            valid = PASSWORDS.verify(encoded or _DUMMY_HASH, password)
        return bool(encoded) and valid
    except (VerificationError, InvalidHashError):
        return False


def public_user(row: dict[str, Any] | sqlite3.Row) -> dict[str, Any]:
    return {
        key: (bool(row[key]) if key in {"email_verified", "must_change_password"} else row[key])
        for key in (
            "id",
            "username",
            "email",
            "display_name",
            "role",
            "status",
            "email_verified",
            "must_change_password",
            "created_at",
            "updated_at",
        )
    }


def audit(
    conn: sqlite3.Connection,
    action: str,
    actor: str | None = None,
    subject: str | None = None,
    detail: str = "",
) -> None:
    conn.execute(
        "INSERT INTO auth_audit_events(id,actor_user_id,subject_user_id,action,detail,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (identifier("aud"), actor, subject, action, detail, time.time()),
    )


def issue_token(
    conn: sqlite3.Connection,
    purpose: str,
    *,
    user_id: str | None = None,
    address: str | None = None,
    role: str | None = None,
    creator: str | None = None,
    ttl: int = 1800,
) -> tuple[str, str]:
    token, token_id, now = secret(), identifier("tok"), time.time()
    conn.execute(
        "INSERT INTO auth_tokens(id,token_hash,purpose,user_id,email,role,created_by,created_at,expires_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (token_id, digest(token), purpose, user_id, address, role, creator, now, now + ttl),
    )
    return token_id, token


def valid_token(conn: sqlite3.Connection, token: str, purpose: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM auth_tokens WHERE token_hash=? AND purpose=? AND expires_at>? "
        "AND consumed_at IS NULL AND revoked_at IS NULL",
        (digest(token.strip()), purpose, time.time()),
    ).fetchone()
    if not row:
        fail(400, "invalid_link", "This link or code has expired, was revoked, or has already been used.")
    return cast(sqlite3.Row, row)


def throttle(key: str, limit: int, window: int = 300) -> None:
    now = time.time()
    with store().transaction() as conn:
        hashed = digest(key)
        row = conn.execute("SELECT * FROM auth_rate_limits WHERE key=?", (hashed,)).fetchone()
        if row and row["started_at"] + window > now:
            if row["attempts"] >= limit:
                raise HTTPException(
                    429,
                    detail={"code": "rate_limited", "message": "Please try again later."},
                    headers={"Retry-After": str(max(1, int(row["started_at"] + window - now)))},
                )
            conn.execute("UPDATE auth_rate_limits SET attempts=attempts+1 WHERE key=?", (hashed,))
        else:
            conn.execute("INSERT OR REPLACE INTO auth_rate_limits VALUES(?,?,1)", (hashed, now))

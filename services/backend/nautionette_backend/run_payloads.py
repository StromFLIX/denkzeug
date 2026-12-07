"""Bounded, display-safe projections of recorded values for the run inspector."""

from __future__ import annotations

import json
import re
from typing import Literal, NotRequired, TypedDict

from pydantic import JsonValue, TypeAdapter, ValidationError


class RecordedValue(TypedDict):
    state: Literal["recorded", "truncated", "undecodable", "redacted"]
    value: NotRequired[JsonValue]
    characters: NotRequired[int]
    redacted: NotRequired[bool]


MAX_INSPECT_CHARS = 64_000
_JSON = TypeAdapter(JsonValue)
_SECRET_KEYS = {
    "authorization",
    "proxyauthorization",
    "cookie",
    "cookies",
    "setcookie",
    "apikey",
    "xapikey",
    "token",
    "accesstoken",
    "refreshtoken",
    "idtoken",
    "password",
    "passwd",
    "secret",
    "clientsecret",
    "privatekey",
    "credentials",
    "credential",
    "signature",
    "xhubsignature",
    "xhubsignature256",
    "xauthtoken",
    "xamzsecuritytoken",
    "accesskey",
    "secretaccesskey",
}
_SECRET_TEXT = re.compile(
    r"(?i)(\b(?:bearer|basic)\s+)[a-z0-9._~+/=-]+|"
    r"([?&](?:api[_-]?key|access[_-]?token|token|secret|password|signature|x-amz-signature)=)[^&\s\"#]+|"
    r"(https?://)[^/@\s]+:[^/@\s]+@|"
    r"\b(?:gh[pousr]_[a-z0-9_]{16,}|github_pat_[a-z0-9_]{20,}|sk-[a-z0-9_-]{20,})\b"
)
_REDACTED = "[redacted]"


def _sanitize(value: JsonValue, depth: int = 0) -> tuple[JsonValue, bool]:
    if depth > 80:
        return _REDACTED, True
    if isinstance(value, dict):
        cleaned: dict[str, JsonValue] = {}
        redacted = False
        for key, item in value.items():
            if re.sub(r"[^a-z0-9]", "", key.lower()) in _SECRET_KEYS:
                cleaned[key], redacted = _REDACTED, True
            else:
                cleaned[key], changed = _sanitize(item, depth + 1)
                redacted |= changed
        return cleaned, redacted
    if isinstance(value, list):
        items = [_sanitize(item, depth + 1) for item in value]
        return [item for item, _ in items], any(changed for _, changed in items)
    if not isinstance(value, str):
        return value, False
    if value.lstrip().startswith(("{", "[")) and not value.startswith(_REDACTED):
        try:
            parsed = _JSON.validate_json(value)
        except ValidationError:
            pass
        else:
            cleaned, changed = _sanitize(parsed, depth + 1)
            return (json.dumps(cleaned, ensure_ascii=False), True) if changed else (value, False)
    text, count = _SECRET_TEXT.subn(lambda m: next((g for g in m.groups() if g), "") + _REDACTED, value)
    return text, bool(count)


def recorded_value(value: object, limit: int = MAX_INSPECT_CHARS) -> RecordedValue:
    try:
        validated = _JSON.validate_python(value)
        cleaned, redacted = _sanitize(validated)
        text = (
            cleaned if isinstance(cleaned, str) else json.dumps(cleaned, ensure_ascii=False, allow_nan=False)
        )
    except (ValueError, RecursionError):
        return {"state": "undecodable"}
    if len(text) > limit:
        return {"state": "truncated", "value": text[:limit], "characters": len(text), "redacted": redacted}
    return {"state": "redacted" if redacted else "recorded", "value": cleaned}

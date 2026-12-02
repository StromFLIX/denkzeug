"""Prefixed, self-identifying entity IDs and backwards-compatible validators.

New records are minted with a short, unambiguous type prefix (e.g. ``ch_``,
``wfr_``, ``usr_``) so logs, traces, URLs, and search immediately identify what
an ID refers to. Validators continue to accept legacy bare-hex IDs so existing
rows, worktrees, S3 keys, and Temporal runs keep working without migration.
"""

from __future__ import annotations

import re
import time
import uuid

# Prefix -> (canonical entity kind, default hex length).
# Keep prefixes lowercase ASCII without underscores so splitting on the first
# underscore is always unambiguous.
PREFIX_SPECS: dict[str, tuple[str, int]] = {
    "usr": ("user", 32),
    "ws": ("workspace", 32),
    "ses": ("session", 32),
    "idn": ("identity", 32),
    "tok": ("auth_token", 32),
    "aud": ("audit_event", 32),
    "eml": ("mail", 32),
    "key": ("api_key", 32),
    "wf": ("workflow", 32),
    "wfr": ("run", 12),
    "sch": ("schedule", 32),
    "ch": ("chat", 12),
    "msg": ("message", 12),
    "trn": ("turn", 12),
    "img": ("image", 32),
    "out": ("output", 32),
    "ouf": ("output_file", 32),
    "upl": ("output_upload", 32),
    "cln": ("cleanup_plan", 32),
    "agt": ("agent", 12),
    "call": ("agent_call", 32),
    "prj": ("project", 32),
    "pkg": ("package", 32),
    "pkgr": ("package_revision", 32),
    "app": ("app_instance", 32),
    "art": ("artcraft_install", 32),
    "mwait": ("mcp_auth_wait", 32),
    "mcpo": ("mcp_oauth", 32),
    "ghm": ("github_mention", 32),
    "shl": ("self_heal", 16),
}

PREFIX_KINDS: dict[str, str] = {prefix: kind for prefix, (kind, _) in PREFIX_SPECS.items()}

CHAT_ID_PATTERN = r"^(?:ch_)?[a-f0-9]{12}$"
PROJECT_ID_PATTERN = r"^(?:prj_)?[a-f0-9]{32}$"
OUTPUT_ID_PATTERN = r"^(?:out_)?[a-f0-9]{32}$"
OUTPUT_FILE_ID_PATTERN = r"^(?:ouf_)?[a-f0-9]{32}$"
OUTPUT_UPLOAD_ID_PATTERN = r"^(?:upl_)?[a-f0-9]{32}$"
CLEANUP_PLAN_ID_PATTERN = r"^(?:cln_)?[a-f0-9]{32}$"

_CHAT_ID_RE = re.compile(CHAT_ID_PATTERN)
_PROJECT_ID_RE = re.compile(PROJECT_ID_PATTERN)
_OUTPUT_ID_RE = re.compile(OUTPUT_ID_PATTERN)
_PREFIXED_ID_RE = re.compile(r"^([a-z]{2,8})_[A-Za-z0-9][A-Za-z0-9_.:-]{3,160}$")


def new_id(prefix: str, hex_length: int | None = None) -> str:
    """Mint a new prefixed random hex identifier."""
    spec = PREFIX_SPECS.get(prefix)
    if spec is None:
        raise ValueError(f"Unknown ID prefix: {prefix}")
    length = spec[1] if hex_length is None else hex_length
    if length < 6 or length > 32:
        raise ValueError(f"hex_length must be between 6 and 32, got {length}")
    return f"{prefix}_{uuid.uuid4().hex[:length]}"


def new_workflow_run_id(workflow_name: str, *, now: int | None = None) -> str:
    """Mint a Temporal- and search-friendly workflow run ID with the ``wfr_`` prefix."""
    ts = int(time.time()) if now is None else int(now)
    return f"wfr_{workflow_name}-{ts}-{uuid.uuid4().hex[:6]}"


def new_schedule_id(workflow_name: str) -> str:
    """Mint an independent schedule ID with the ``sch_`` prefix."""
    return f"sch_{workflow_name}--{uuid.uuid4().hex}"


def is_chat_id(value: str) -> bool:
    """Return True for a valid chat ID (new ``ch_`` prefixed or legacy 12-hex)."""
    return isinstance(value, str) and bool(_CHAT_ID_RE.fullmatch(value))


def is_project_id(value: str) -> bool:
    """Return True for a valid project ID (new ``prj_`` prefixed or legacy 32-hex)."""
    return isinstance(value, str) and bool(_PROJECT_ID_RE.fullmatch(value))


def is_output_id(value: str) -> bool:
    """Return True for a valid chat output ID (new ``out_`` prefixed or legacy 32-hex)."""
    return isinstance(value, str) and bool(_OUTPUT_ID_RE.fullmatch(value))


def parse_prefix(value: str) -> str | None:
    """Return the recognized prefix if ``value`` looks like a prefixed entity ID."""
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    match = _PREFIXED_ID_RE.fullmatch(trimmed)
    if not match:
        return None
    prefix = str(match.group(1))
    return prefix if prefix in PREFIX_SPECS else None


def kind_for_id(value: str) -> str | None:
    """Return the canonical entity kind for a prefixed ID, or None if unrecognized."""
    prefix = parse_prefix(value)
    return PREFIX_KINDS.get(prefix) if prefix else None

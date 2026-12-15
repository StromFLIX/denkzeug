"""Classify changed repository paths for CI job gating (stdlib only)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ZERO_SHA = "0" * 40

ALL_IMAGES: list[dict[str, str]] = [
    {"name": "backend", "context": ".", "file": "services/backend/Dockerfile"},
    {"name": "backup", "context": ".", "file": "services/backup/Dockerfile"},
    {"name": "app-sandbox", "context": ".", "file": "services/app-sandbox/Dockerfile"},
    {"name": "worker", "context": ".", "file": "services/worker/Dockerfile"},
    {"name": "workflow-mcp", "context": ".", "file": "services/workflow-mcp/Dockerfile"},
    {
        "name": "docker-broker-rust-staging",
        "context": ".",
        "file": "services/docker-broker-rust/Dockerfile.staging",
    },
    {
        "name": "docker-broker-rust-scratch",
        "context": ".",
        "file": "services/docker-broker-rust/Dockerfile.spike",
    },
    {"name": "frontend", "context": "services/frontend", "file": "services/frontend/Dockerfile"},
    {"name": "website", "context": ".", "file": "services/website/Dockerfile"},
    {"name": "agentgateway", "context": "services/agentgateway", "file": "services/agentgateway/Dockerfile"},
    {"name": "stt", "context": "services/stt", "file": "services/stt/Dockerfile"},
    {"name": "temporal", "context": "infra/temporal", "file": "infra/temporal/Dockerfile"},
    {"name": "temporal-tools", "context": "infra/temporal", "file": "infra/temporal/Dockerfile.tools"},
    {"name": "temporal-legacy", "context": "infra/temporal", "file": "infra/temporal/Dockerfile.legacy"},
    {
        "name": "temporal-tools-legacy",
        "context": "infra/temporal",
        "file": "infra/temporal/Dockerfile.tools-legacy",
    },
    {
        "name": "temporal-controller",
        "context": ".dependency-controller",
        "file": ".dependency-controller/context/Dockerfile.controller",
    },
    {"name": "maxio", "context": "infra/maxio", "file": "infra/maxio/Dockerfile"},
    {"name": "postgres", "context": "infra/postgres", "file": "infra/postgres/Dockerfile"},
    {"name": "otel-collector", "context": "infra/otel-collector", "file": "infra/otel-collector/Dockerfile"},
]

IMAGE_TRIGGERS: dict[str, tuple[str, ...]] = {
    "backend": ("services/backend/", "services/cli/", "libs/nautionette/", "pyproject.toml", "uv.lock"),
    "backup": (
        "services/backup/",
        "scripts/backup_restore.py",
        "services/backend/nautionette_backend/backup_archive.py",
    ),
    "app-sandbox": ("services/app-sandbox/", "services/backend/nautionette_backend/app_sandbox.py"),
    "worker": ("services/worker/", "libs/nautionette/", "pyproject.toml", "uv.lock"),
    "workflow-mcp": ("services/workflow-mcp/", "libs/nautionette/", "pyproject.toml", "uv.lock"),
    "docker-broker-rust-staging": (
        "services/docker-broker-rust/",
        "services/backup/",
        "scripts/backup_restore.py",
        "services/backend/nautionette_backend/backup_archive.py",
        "images/source-fingerprints.json",
    ),
    "docker-broker-rust-scratch": (
        "services/docker-broker-rust/",
        "services/backup/",
        "scripts/backup_restore.py",
        "services/backend/nautionette_backend/backup_archive.py",
        "images/source-fingerprints.json",
    ),
    "frontend": ("services/frontend/",),
    "website": ("services/website/",),
    "agentgateway": ("services/agentgateway/",),
    "stt": ("services/stt/",),
    "temporal": ("infra/temporal/",),
    "temporal-tools": ("infra/temporal/",),
    "temporal-legacy": ("infra/temporal/",),
    "temporal-tools-legacy": ("infra/temporal/",),
    "temporal-controller": (
        "infra/temporal/",
        "scripts/temporal_deploy",
        "scripts/staging_refresh_host.py",
        "libs/nautionette/src/nautionette/temporal_state.py",
    ),
    "maxio": ("infra/maxio/",),
    "postgres": ("infra/postgres/",),
    "otel-collector": ("infra/otel-collector/",),
}


def _matches_any(paths: list[str], prefixes: tuple[str, ...]) -> bool:
    return any(path == p or path.startswith(p) for path in paths for p in prefixes)


def classify(paths: list[str] | None, *, force_full: bool = False) -> dict[str, object]:
    """Return CI job flags and the filtered image build matrix."""
    if force_full or paths is None:
        return {
            "python": True,
            "rust_broker": True,
            "frontend": True,
            "speech": True,
            "temporal_upgrade": True,
            "agent_images": True,
            "compose": True,
            "images": ALL_IMAGES,
        }

    ci_touched = _matches_any(paths, (".github/workflows/ci.yml", "scripts/ci_changes.py"))
    python = ci_touched or _matches_any(
        paths,
        (
            "libs/",
            "services/backend/",
            "services/backup/",
            "services/worker/",
            "services/workflow-mcp/",
            "services/agentgateway/",
            "scripts/",
            "tests/",
            "pyproject.toml",
            "uv.lock",
            "docker-compose",
            ".github/workflows/",
            "images/source-fingerprints.json",
            "README.md",
            "docs/",
            "branding/",
            ".python-version",
        ),
    )
    rust_broker = ci_touched or _matches_any(
        paths,
        (
            "services/docker-broker-rust/",
            "services/backup/",
            "docker-compose",
            "images/source-fingerprints.json",
        ),
    )
    frontend = ci_touched or _matches_any(
        paths,
        (
            "services/frontend/",
            "services/website/",
            "services/backend/nautionette_backend/app_sandbox.py",
        ),
    )
    speech = ci_touched or _matches_any(paths, ("services/stt/",))
    temporal_upgrade = _matches_any(
        paths,
        (
            "infra/temporal/",
            "infra/postgres/",
            "scripts/temporal_deploy",
            "scripts/check_temporal_",
            "scripts/staging_refresh_host.py",
            "libs/nautionette/src/nautionette/temporal_state.py",
            "tests/test_temporal_",
            "docker-compose",
        ),
    )
    agent_images = _matches_any(
        paths,
        (
            "images/",
            "services/docker-broker-rust/",
            "tests/agent/",
            "scripts/prepare_artcraft_test.py",
            "scripts/check-pi-dev-tools.sh",
            "scripts/publish_agent_images.py",
            "scripts/image_context.py",
            "libs/nautionette/src/nautionette/artcraft.py",
        ),
    )
    compose = ci_touched or _matches_any(
        paths,
        ("docker-compose", ".env.example", "scripts/check_compose_identity.py"),
    )
    images = [item for item in ALL_IMAGES if _matches_any(paths, IMAGE_TRIGGERS[item["name"]])]
    return {
        "python": python,
        "rust_broker": rust_broker,
        "frontend": frontend,
        "speech": speech,
        "temporal_upgrade": temporal_upgrade,
        "agent_images": agent_images,
        "compose": compose,
        "images": images,
    }


def changed_paths_from_git(base: str, head: str) -> list[str] | None:
    if base == ZERO_SHA or not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, head)):
        return None
    result = subprocess.run(  # noqa: S603 - fixed git diff command with validated SHAs
        ["/usr/bin/git", "diff", "--no-renames", "--name-only", "-z", f"{base}..{head}", "--"],
        capture_output=True,
        text=True,
        errors="surrogateescape",
        check=False,
    )
    if result.returncode != 0:
        return None
    return [path for path in result.stdout.split("\0") if path]


def main() -> None:
    force_full = os.environ.get("CI_FULL_RUN", "").lower() == "true"

    paths: list[str] | None = None
    if not force_full:
        base = os.environ.get("CI_DIFF_BASE", "").strip()
        head = os.environ.get("GITHUB_SHA", "").strip()
        paths = changed_paths_from_git(base, head)

    result = classify(paths, force_full=force_full)
    output_path = os.environ.get("GITHUB_OUTPUT")
    lines = [
        f"python={str(result['python']).lower()}",
        f"rust_broker={str(result['rust_broker']).lower()}",
        f"frontend={str(result['frontend']).lower()}",
        f"speech={str(result['speech']).lower()}",
        f"temporal_upgrade={str(result['temporal_upgrade']).lower()}",
        f"agent_images={str(result['agent_images']).lower()}",
        f"compose={str(result['compose']).lower()}",
        f"has_images={str(bool(result['images'])).lower()}",
        f"images={json.dumps(result['images'])}",
    ]
    if output_path:
        with Path(output_path).open("a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(line + "\n")
    for line in lines:
        print(line)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ci_changes error: {exc}", file=sys.stderr)
        sys.exit(1)

"""Seal the format-2 recovery point after the capture controller freezes writers.

This module does not acquire the fleet-wide write fence or stop services. It
accepts only the result of trusted host inventory, not paths from an API request.
The caller must serialize backup, deployment and restore, and verify the fence
before and after sealing. Do not invoke this on active filesystem writers.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from typing import TypedDict

from scripts import backup_restore
from scripts.backup_host import sync_directory, timestamp, transfer, write


class Dataset(TypedDict):
    name: str
    mountpoint: Path
    labels: dict[str, str]


def _sqlite_copy(source: Path, target: Path) -> None:
    # The controller freezes application writes, not SQLite's internal WAL
    # mechanics. Never copy the database, WAL or SHM as separate files.
    backup_restore.require(
        source.is_file() and not source.is_symlink(), "Backend SQLite database is missing or redirected"
    )
    info = source.stat()
    backup_restore.require(info.st_nlink == 1, "Backend SQLite database has unexpected hardlinks")
    with (
        closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as origin,
        closing(sqlite3.connect(target)) as copy,
    ):
        origin.backup(copy)
        backup_restore.require(
            copy.execute("PRAGMA quick_check").fetchall() == [("ok",)], "SQLite check failed"
        )
    os.chown(target, info.st_uid, info.st_gid)
    shutil.copystat(source, target)


def _backend_copy(source: Path, target: Path) -> None:
    backup_restore.command(
        "/usr/bin/rsync",
        "-aHAXS",
        "--numeric-ids",
        "--exclude=/nautionette.db",
        "--exclude=/nautionette.db-wal",
        "--exclude=/nautionette.db-shm",
        "--exclude=/nautionette.db-journal",
        "--",
        f"{source}/",
        f"{target}/",
        timeout=7200,
    )
    _sqlite_copy(source / "nautionette.db", target / "nautionette.db")


def seal(
    root: Path,
    *,
    project: str,
    environment: str,
    release: str,
    core: Mapping[str, Dataset],
    dynamic: Mapping[str, Dataset],
    postgres_image: str,
    verify_fence: Callable[[], None],
) -> None:
    """Populate a new root-owned point and verify it with the restore reader.

    PostgreSQL, MaxIO and the gateway must be cleanly shut down. The backend
    may stay online with its mutations fenced, including all non-SQLite writes.
    The caller must not advertise this directory directly, even on success.
    """
    backup_restore.private(root.parent)
    backup_restore.require(backup_restore.matches(backup_restore.ID, root.name), "Invalid snapshot ID")
    backup_restore.require(set(core) == backup_restore.CORE, "Incomplete core dataset inventory")
    backup_restore.require(
        backup_restore.matches(backup_restore.PROJECT, project)
        and backup_restore.matches(backup_restore.RELEASE, environment)
        and backup_restore.matches(backup_restore.RELEASE, release),
        "Invalid deployment identity",
    )
    names = {key: item["name"] for key, item in core.items()}
    backup_restore.require(
        all(backup_restore.matches(backup_restore.VOLUME, name) for name in names.values())
        and len(set(names.values())) == len(names)
        and not set(dynamic).intersection(set(names.values()) | set(core)),
        "Core dataset names overlap or are invalid",
    )
    labels = {key: item["labels"] for key, item in dynamic.items()}
    backup_restore.require(
        all(
            key == item["name"] and backup_restore.dynamic_labels(key, item["labels"], names["workflows"])
            for key, item in dynamic.items()
        ),
        "Invalid dynamic volume ownership",
    )
    backup_restore.require(
        backup_restore.matches(re.compile(r"sha256:[0-9a-f]{64}"), postgres_image),
        "Invalid PostgreSQL image identity",
    )
    sources = {**core, **dynamic}
    seen: set[Path] = set()
    mounts = backup_restore.mounts()
    for item in sources.values():
        source = backup_restore.directory(item["mountpoint"])
        backup_restore.require(
            source.name == "_data" and source.parent.name == item["name"], "Invalid volume mountpoint"
        )
        backup_restore.no_nested_mounts(source, mounts, allow_root=False)
        backup_restore.require(
            source not in seen and not backup_restore.beneath(root, source), "Volume mountpoints overlap"
        )
        seen.add(source)
    verify_fence()
    root.mkdir(mode=0o700)
    try:
        datasets = root / "datasets"
        datasets.mkdir(mode=0o700)
        digests: dict[str, dict[str, str | int]] = {}
        for key, item in sorted(sources.items()):
            source = item["mountpoint"]
            target = datasets / key
            target.mkdir(mode=0o700)
            if key == "backend-data":
                _backend_copy(source, target)
                digest = backup_restore.fingerprint(target)
            else:
                expected = backup_restore.fingerprint(source)
                transfer(source, target)
                digest = backup_restore.fingerprint(target)
                backup_restore.require(
                    digest == expected, "Dataset metadata or contents changed during capture"
                )
            digests[key] = digest
        backup_restore.check_postgres_shutdown(root, postgres_image)
        verify_fence()
        os.sync()
        write(
            root,
            "manifest.json",
            {
                "format": 2,
                "id": root.name,
                "app": project,
                "environment": environment,
                "release": release,
                "created_at": timestamp(),
                "core": names,
                "dynamic": labels,
                "datasets": digests,
                "bytes": sum(int(item["bytes"]) for item in digests.values()),
                "fingerprint": "tree-v1",
                "postgres": {"kind": "physical", "major": "17", "image_id": postgres_image, "sealed": True},
            },
        )
        # Check exactly what offline restore will accept before leaving the fence.
        backup_restore.verify(root)
        sync_directory(root.parent)
    except BaseException:
        shutil.rmtree(root)
        sync_directory(root.parent)
        raise

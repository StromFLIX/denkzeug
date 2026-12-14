"""Helper operations executed inside short-lived volume-mounted containers.

This module runs inside the `backup` image itself when spawned as a private
helper container (`--network=none`, `--rm`, mounting stack volumes and the
private backup staging volume). It never requires Docker socket access or host
`/var/lib/docker` path assumptions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess  # noqa: S404 -- fixed system tools; no shell
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

from scripts import backup_restore

_RSYNC = "/usr/bin/rsync"
_DU = "/usr/bin/du"
_FIND = "/usr/bin/find"
_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}


def _run(*args: str, timeout: int = 7200) -> str:
    result = subprocess.run(  # noqa: S603
        args,
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=_ENV,
    )
    return result.stdout


def _sqlite_copy(source: Path, target: Path) -> None:
    """Create a standalone, integrity-checked copy of a quiescent SQLite WAL database.

    When the source volume is mounted read-only (as in our `--network=none` helper),
    SQLite cannot create a `-shm` index file next to a closed or uncheckpointed WAL
    database (`unable to open database file` / `attempt to write a readonly database`).
    Because all writers are already fenced (during live backup) or stopped (during
    pre-restore safety capture), staging `db` + `-wal` + `-journal` into a private
    writable directory before running `origin.backup(copy)` recovers every committed
    WAL frame cleanly without ever needing write access to the source volume.
    """
    if not source.is_file() or source.is_symlink():
        raise backup_restore.Rejected("Backend SQLite database is missing or redirected")
    info = source.stat()
    if info.st_nlink != 1:
        raise backup_restore.Rejected("Backend SQLite database has unexpected hardlinks")

    parent = source.parent
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".sqlite-stage-") as stage_raw:
        stage = Path(stage_raw)
        for suffix in ("", "-wal", "-journal"):
            candidate = parent / f"{source.name}{suffix}"
            if not os.path.lexists(candidate):
                continue
            if not candidate.is_file() or candidate.is_symlink():
                raise backup_restore.Rejected(f"SQLite file is invalid: {candidate.name}")
            shutil.copyfile(candidate, stage / candidate.name)
        with (
            closing(sqlite3.connect(stage / source.name)) as origin,
            closing(sqlite3.connect(target)) as copy,
        ):
            origin.backup(copy)
            if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise backup_restore.Rejected("SQLite integrity check failed")

    os.chown(target, info.st_uid, info.st_gid)
    shutil.copystat(source, target)


def _rsync(source: Path, target: Path, *, excludes: tuple[str, ...] = (), delete: bool = False) -> None:
    args = [_RSYNC, "-aHAXS", "--numeric-ids"]
    if delete:
        args.append("--delete")
    for pattern in excludes:
        args.append(f"--exclude={pattern}")
    args.extend(["--", f"{source}/", f"{target}/"])
    _run(*args, timeout=7200)


def _clear_directory(target: Path) -> None:
    for child in target.iterdir():
        info = child.lstat()
        if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
            shutil.rmtree(child)
        else:
            child.unlink()


def cmd_inventory(volumes_dir: Path) -> dict[str, Any]:
    datasets: list[dict[str, Any]] = []
    for entry in sorted(volumes_dir.iterdir()):
        if not entry.is_dir():
            continue
        size_out = _run(_DU, "-sbx", "--", str(entry), timeout=600)
        size = int(size_out.split()[0])
        entries = len(_run(_FIND, str(entry), "-xdev", "-printf", ".", timeout=600))
        datasets.append({"name": entry.name, "bytes": size, "entries": entries})
    return {"datasets": datasets}


def _backend_stamp(base: Path) -> tuple[str, dict[str, tuple[int, ...]]]:
    signature = hashlib.sha256()
    sqlite_meta: dict[str, tuple[int, ...]] = {}
    pending = [base]
    while pending:
        path = pending.pop()
        if path == base / "nautionette.db-shm":
            continue
        item = path.lstat()
        stamp: tuple[int, ...] = (
            item.st_dev,
            item.st_ino,
            item.st_mode,
            item.st_size,
            item.st_mtime_ns,
            item.st_ctime_ns,
        )
        if path == base:
            stamp = stamp[:3]
        relative = str(path.relative_to(base))
        if relative == "nautionette.db-wal":
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise backup_restore.Rejected("Backend SQLite WAL identity is invalid")
                stamp = (*stamp[:-1], info.st_uid, info.st_gid)
                signature.update(hashlib.file_digest(stream, "sha256").digest())
        if relative in {".", "nautionette.db", "nautionette.db-wal", "nautionette.db-journal"}:
            sqlite_meta[relative] = stamp
        signature.update(repr((relative, stamp)).encode("utf-8", "surrogateescape"))
        if stat.S_ISDIR(item.st_mode) and not stat.S_ISLNK(item.st_mode):
            pending.extend(sorted(path.iterdir(), reverse=True))
    return signature.hexdigest(), sqlite_meta


def cmd_capture(volumes_dir: Path, target_root: Path, meta_path: Path) -> dict[str, Any]:
    """Copy every mounted volume into target_root/datasets/<key> and verify tree-v1 fingerprints."""
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    target_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    datasets_dir = target_root / "datasets"
    datasets_dir.mkdir(mode=0o700, exist_ok=True)

    digests: dict[str, dict[str, str | int]] = {}
    keys = sorted(set(meta["core"]) | set(meta["dynamic"]))
    for key in keys:
        source = volumes_dir / key
        if not source.is_dir():
            raise backup_restore.Rejected(f"Missing mounted dataset: {key}")
        dest = datasets_dir / key
        dest.mkdir(mode=0o700, exist_ok=True)
        if key == "backend-data":
            before_sig, before_sqlite = _backend_stamp(source)
            _rsync(
                source,
                dest,
                excludes=(
                    "/nautionette.db",
                    "/nautionette.db-wal",
                    "/nautionette.db-shm",
                    "/nautionette.db-journal",
                ),
            )
            _sqlite_copy(source / "nautionette.db", dest / "nautionette.db")
            after_sig, after_sqlite = _backend_stamp(source)
            if before_sig != after_sig or before_sqlite != after_sqlite:
                raise backup_restore.Rejected("Backend data changed while sealing snapshot")
            digest = backup_restore.fingerprint(dest)
        else:
            # All writer services for this dataset are already cleanly stopped and verified
            # free of foreign containers; copy once and hash the sealed destination directly
            # instead of hashing the entire dataset twice while the stack is offline.
            _rsync(source, dest)
            digest = backup_restore.fingerprint(dest)
        digests[key] = digest

    pg = datasets_dir / "postgres-data"
    pg_version = (pg / "PG_VERSION").read_text(encoding="ascii").strip()
    if os.path.lexists(pg / "postmaster.pid"):
        raise backup_restore.Rejected("PostgreSQL postmaster.pid is still present; shutdown was not clean")

    manifest: dict[str, Any] = {
        "format": 2,
        "id": meta["id"],
        "app": meta["app"],
        "environment": meta["environment"],
        "release": meta["release"],
        "created_at": meta["created_at"],
        "core": meta["core"],
        "dynamic": meta["dynamic"],
        "datasets": digests,
        "bytes": sum(int(item["bytes"]) for item in digests.values()),
        "fingerprint": "tree-v1",
        "postgres": {
            "kind": "physical",
            "major": pg_version,
            "image_id": meta["postgres_image"],
            "sealed": True,
        },
    }
    tmp = target_root / "manifest.json.tmp"
    with tmp.open("w", encoding="utf-8") as stream:
        json.dump(manifest, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(target_root / "manifest.json")
    os.sync()

    # Self-verify manifest structure and PostgreSQL shutdown markers without re-hashing
    # every byte a second time (every dataset's tree-v1 fingerprint was just computed above).
    verified = backup_restore.load_manifest(target_root)
    return {"manifest": verified}


def cmd_apply(volumes_dir: Path, snapshot_root: Path) -> dict[str, Any]:
    """Replace mounted target volumes with verified snapshot datasets and re-verify fingerprints."""
    manifest = backup_restore.verify(snapshot_root)
    datasets = manifest["datasets"]
    for key, expected in sorted(datasets.items()):
        source = snapshot_root / "datasets" / key
        target = volumes_dir / key
        if not target.is_dir():
            raise backup_restore.Rejected(f"Target volume mount missing for dataset: {key}")
        _clear_directory(target)
        _rsync(source, target)
        actual = backup_restore.fingerprint(target)
        if actual != expected:
            raise backup_restore.Rejected(f"Restored volume failed checksum verification: {key}")
    os.sync()
    return {"restored": sorted(datasets.keys()), "bytes": manifest["bytes"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    inv = sub.add_parser("inventory")
    inv.add_argument("--volumes", type=Path, required=True)

    cap = sub.add_parser("capture")
    cap.add_argument("--volumes", type=Path, required=True)
    cap.add_argument("--target", type=Path, required=True)
    cap.add_argument("--meta", type=Path, required=True)

    app = sub.add_parser("apply")
    app.add_argument("--volumes", type=Path, required=True)
    app.add_argument("--snapshot", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "inventory":
            out = cmd_inventory(args.volumes)
        elif args.cmd == "capture":
            out = cmd_capture(args.volumes, args.target, args.meta)
        else:
            out = cmd_apply(args.volumes, args.snapshot)
    except Exception as exc:  # noqa: BLE001 -- structured helper error reporting
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, **out}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

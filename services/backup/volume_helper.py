"""Helper operations executed inside short-lived, socketless, networkless containers.

This module runs inside the `backup-tools` image when spawned by `docker-broker`
with `--network=none` and explicit volume mounts. It never mounts or accesses
`/var/run/docker.sock`, never requires host `/var/lib/docker` paths, and handles
all data-plane work:
  - `inventory`: measure dataset sizes/entry counts + staging free capacity
  - `capture`: copy stack volumes into `/staging/snapshots/<job_id>`, run SQLite
    `.backup()` + `PRAGMA quick_check`, compute `tree-v1` fingerprints, write manifest
  - `package`: stream `tar | pigz | age --encrypt` from `/staging/snapshots/<job_id>`
    directly into `/archives/denkzeug-<job_id>.tar.gz.age`, returning SHA-256 + size
  - `discard`: remove `/staging/snapshots/<job_id>` and prune stale >6h staging dirs
  - `verify-restore`: read `AGE-SECRET-KEY-1…` from stdin (never CLI/env/disk!),
    stream `age --decrypt | tar --extract` into `/staging/snapshots/prepared-<token>`,
    run full `tree-v1` verification, return manifest + staging free space
  - `apply`: clear target volumes, copy verified snapshot datasets, and re-verify
    every dataset's `tree-v1` fingerprint
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess  # noqa: S404 -- fixed system tools; no shell
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from scripts import backup_restore

try:
    from services.backup import backup_archive
except ImportError:  # pragma: no cover -- local dev / test import fallback
    from nautionette_backend import backup_archive  # type: ignore[no-redef]

APP_UID = 10001
BACKUP_ID = re.compile(r"^[0-9a-f]{32}$")
AGE_SECRET_LINE = re.compile(r"^AGE-SECRET-KEY-1[QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L]{58}$")
_RSYNC = "/usr/bin/rsync"
_DU = "/usr/bin/du"
_FIND = "/usr/bin/find"
_AGE = "/usr/bin/age"
_TAR = "/usr/bin/tar"
_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}


def _emit_progress(
    *,
    stage: str,
    detail: str,
    current: int | None = None,
    total: int | None = None,
    dataset: str | None = None,
    bytes_done: int | None = None,
    bytes_total: int | None = None,
) -> None:
    """Emit a single-line structured JSON progress event on stderr for docker-broker."""
    payload: dict[str, Any] = {"progress": True, "stage": stage, "detail": detail}
    if current is not None:
        payload["current"] = current
    if total is not None:
        payload["total"] = total
    if dataset is not None:
        payload["dataset"] = dataset
    if bytes_done is not None:
        payload["bytes_done"] = max(0, int(bytes_done))
    if bytes_total is not None:
        payload["bytes_total"] = max(0, int(bytes_total))
    try:
        sys.stderr.write(json.dumps(payload) + "\n")
        sys.stderr.flush()
    except OSError:
        pass


def _dir_bytes_fast(path: Path) -> int:
    try:
        out = _run(_DU, "-sbx", "--", str(path), timeout=30)
        return int(out.split()[0])
    except Exception:  # noqa: BLE001 -- best-effort progress meter
        return 0


def _rsync_with_progress(
    source: Path,
    target: Path,
    *,
    excludes: tuple[str, ...] = (),
    delete: bool = False,
    stage: str,
    detail: str,
    index: int,
    total: int,
    dataset: str,
    base_bytes: int,
    total_bytes: int | None,
    guard_space: bool = False,
) -> None:
    """Run rsync while polling copied bytes in target every 1.2s for live progress."""
    stop = threading.Event()

    def _watcher() -> None:
        while not stop.wait(1.2):
            copied = _dir_bytes_fast(target)
            _emit_progress(
                stage=stage,
                detail=detail,
                current=index,
                total=total,
                dataset=dataset,
                bytes_done=base_bytes + copied,
                bytes_total=total_bytes,
            )

    thread = threading.Thread(target=_watcher, daemon=True)
    thread.start()
    try:
        _rsync(source, target, excludes=excludes, delete=delete, guard_space=guard_space)
    finally:
        stop.set()
        thread.join(timeout=2.0)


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


def extract_secret_key(raw: str) -> str:
    """Extract and validate a single native age secret key line (supports full key files)."""
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if AGE_SECRET_LINE.fullmatch(stripped):
            return stripped
    raise backup_restore.Rejected("Enter a valid AGE-SECRET-KEY-1… recovery key.")


def _sqlite_copy(source: Path, target: Path, *, guard_space: bool = False) -> None:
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
            if guard_space:
                with candidate.open("rb") as src, (stage / candidate.name).open("wb") as dst:
                    while chunk := src.read(1024 * 1024):
                        backup_archive.check_backup_space(stage, pending_bytes=len(chunk))
                        dst.write(chunk)
            else:
                shutil.copyfile(candidate, stage / candidate.name)
        with (
            closing(sqlite3.connect(stage / source.name)) as origin,
            closing(sqlite3.connect(target)) as copy,
        ):
            if guard_space:
                pages = 128
                page_size = int(origin.execute("PRAGMA page_size").fetchone()[0])

                def check_space(_status: int, remaining: int, _total: int) -> None:
                    backup_archive.check_backup_space(stage, pending_bytes=min(pages, remaining) * page_size)

                backup_archive.check_backup_space(stage, pending_bytes=page_size * pages)
                origin.backup(copy, pages=pages, progress=check_space)
            else:
                origin.backup(copy)
            if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise backup_restore.Rejected("SQLite integrity check failed")

    os.chown(target, info.st_uid, info.st_gid)
    shutil.copystat(source, target)


def _rsync(
    source: Path,
    target: Path,
    *,
    excludes: tuple[str, ...] = (),
    delete: bool = False,
    guard_space: bool = False,
) -> None:
    args = [_RSYNC, "-aHAXS", "--numeric-ids"]
    if guard_space:
        # Bound writes between checks even for a large single file. A concurrently
        # writing workload can still change free space independently of the backup.
        args.append("--bwlimit=128M")
    if delete:
        args.append("--delete")
    for pattern in excludes:
        args.append(f"--exclude={pattern}")
    args.extend(["--", f"{source}/", f"{target}/"])
    if not guard_space:
        _run(*args, timeout=7200)
        return
    # Leave a buffer for writes made before the monitor can stop the receiver.
    poll_buffer = 64 * 1024**2
    backup_archive.check_backup_space(target, pending_bytes=poll_buffer)
    with subprocess.Popen(  # noqa: S603 -- same fixed command as _run, in its own process group
        args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_ENV, start_new_session=True
    ) as copier:
        try:
            deadline = time.monotonic() + 7200
            while True:
                try:
                    code = copier.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    backup_archive.check_backup_space(target, pending_bytes=poll_buffer)
                    if time.monotonic() >= deadline:
                        raise backup_restore.Rejected("Snapshot copy timed out") from None
                else:
                    backup_archive.check_backup_space(target)
                    if code:
                        raise backup_restore.Rejected("Could not copy backup data to temporary storage")
                    break
        except BaseException:
            # rsync also forks local receiver processes; stop the whole copy, not
            # just the parent, before anyone deletes its partial snapshot.
            if copier.returncode is None:
                try:
                    os.killpg(copier.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            raise


def _clear_directory(target: Path) -> None:
    for child in target.iterdir():
        info = child.lstat()
        if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
            shutil.rmtree(child)
        else:
            child.unlink()


def _staging_space(staging_dir: Path) -> tuple[int, int]:
    snapshots = staging_dir / "snapshots"
    snapshots.mkdir(mode=0o700, parents=True, exist_ok=True)
    space = os.statvfs(snapshots)
    return space.f_bavail * space.f_frsize, snapshots.stat().st_dev


def cmd_inventory(volumes_dir: Path, staging_dir: Path | None = None) -> dict[str, Any]:
    datasets: list[dict[str, Any]] = []
    for entry in sorted(volumes_dir.iterdir()):
        if not entry.is_dir():
            continue
        size_out = _run(_DU, "-sbx", "--", str(entry), timeout=600)
        size = int(size_out.split()[0])
        entries = len(_run(_FIND, str(entry), "-xdev", "-printf", ".", timeout=600))
        datasets.append({"name": entry.name, "bytes": size, "entries": entries})
    result: dict[str, Any] = {"datasets": datasets}
    if staging_dir is not None:
        avail, dev = _staging_space(staging_dir)
        result["available_bytes"] = avail
        result["staging_device"] = dev
    return result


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


def cmd_capture(
    volumes_dir: Path, target_root: Path, meta: dict[str, Any], *, guard_space: bool = False
) -> dict[str, Any]:
    """Copy every mounted volume into target_root/datasets/<key> and verify tree-v1 fingerprints."""
    if target_root.exists():
        shutil.rmtree(target_root)
    target_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    datasets_dir = target_root / "datasets"
    datasets_dir.mkdir(mode=0o700, exist_ok=True)
    if guard_space:
        backup_archive.check_backup_space(target_root)

    digests: dict[str, dict[str, str | int]] = {}
    keys = sorted(set(meta["core"]) | set(meta["dynamic"]))
    total_datasets = len(keys)
    dataset_sizes: dict[str, int] = {}
    for key in keys:
        src = volumes_dir / key
        if src.is_dir():
            dataset_sizes[key] = _dir_bytes_fast(src)
    total_bytes = sum(dataset_sizes.values())
    done_bytes = 0

    for idx, key in enumerate(keys, start=1):
        source = volumes_dir / key
        if not source.is_dir():
            raise backup_restore.Rejected(f"Missing mounted dataset: {key}")
        dest = datasets_dir / key
        dest.mkdir(mode=0o700, exist_ok=True)
        _emit_progress(
            stage="copying",
            detail=f"Copying {key} ({idx}/{total_datasets})…",
            current=idx,
            total=total_datasets,
            dataset=key,
            bytes_done=done_bytes,
            bytes_total=total_bytes,
        )
        if key == "backend-data":
            before_sig, before_sqlite = _backend_stamp(source)
            _rsync_with_progress(
                source,
                dest,
                excludes=(
                    "/nautionette.db",
                    "/nautionette.db-wal",
                    "/nautionette.db-shm",
                    "/nautionette.db-journal",
                ),
                stage="copying",
                detail=f"Copying {key} ({idx}/{total_datasets})…",
                index=idx,
                total=total_datasets,
                dataset=key,
                base_bytes=done_bytes,
                total_bytes=total_bytes,
                guard_space=guard_space,
            )
            _emit_progress(
                stage="copying",
                detail=f"Snapshotting SQLite database ({idx}/{total_datasets})…",
                current=idx,
                total=total_datasets,
                dataset=key,
                bytes_done=done_bytes,
                bytes_total=total_bytes,
            )
            _sqlite_copy(source / "nautionette.db", dest / "nautionette.db", guard_space=guard_space)
            after_sig, after_sqlite = _backend_stamp(source)
            if before_sig != after_sig or before_sqlite != after_sqlite:
                raise backup_restore.Rejected("Backend data changed while sealing snapshot")
            _emit_progress(
                stage="hashing",
                detail=f"Checksumming {key} ({idx}/{total_datasets})…",
                current=idx,
                total=total_datasets,
                dataset=key,
                bytes_done=done_bytes + dataset_sizes.get(key, 0),
                bytes_total=total_bytes,
            )
            digest = backup_restore.fingerprint(dest)
        else:
            # All writer services for this dataset are already cleanly stopped and verified
            # free of foreign containers; copy once and hash the sealed destination directly
            # instead of hashing the entire dataset twice while the stack is offline.
            _rsync_with_progress(
                source,
                dest,
                stage="copying",
                detail=f"Copying {key} ({idx}/{total_datasets})…",
                index=idx,
                total=total_datasets,
                dataset=key,
                base_bytes=done_bytes,
                total_bytes=total_bytes,
                guard_space=guard_space,
            )
            _emit_progress(
                stage="hashing",
                detail=f"Checksumming {key} ({idx}/{total_datasets})…",
                current=idx,
                total=total_datasets,
                dataset=key,
                bytes_done=done_bytes + dataset_sizes.get(key, 0),
                bytes_total=total_bytes,
            )
            digest = backup_restore.fingerprint(dest)
        digests[key] = digest
        done_bytes += int(digest["bytes"])
        _emit_progress(
            stage="hashing",
            detail=f"Sealed {key} ({idx}/{total_datasets})",
            current=idx,
            total=total_datasets,
            dataset=key,
            bytes_done=done_bytes,
            bytes_total=max(total_bytes, done_bytes),
        )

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
    if guard_space:
        backup_archive.check_backup_space(target_root)
    os.sync()

    # Self-verify manifest structure and PostgreSQL shutdown markers without re-hashing
    # every byte a second time (every dataset's tree-v1 fingerprint was just computed above).
    verified = backup_restore.load_manifest(target_root)
    return {"manifest": verified}


def cmd_package(
    staging_dir: Path, archives_dir: Path, job_id: str, recipient: str, *, guard_space: bool = False
) -> dict[str, Any]:
    """Stream `tar | pigz | age --encrypt` from sealed snapshot straight into archives_dir."""
    if not BACKUP_ID.fullmatch(job_id):
        raise backup_restore.Rejected("Invalid backup job ID")
    snapshot = staging_dir / "snapshots" / job_id
    if not snapshot.is_dir():
        raise backup_restore.Rejected("Sealed snapshot not found")
    manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
    total_plain = int(manifest.get("bytes") or 0)
    dataset_count = len(manifest.get("datasets", {}))
    archives_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = archives_dir / f"denkzeug-{job_id}.tar.gz.age"

    _emit_progress(
        stage="encrypting",
        detail="Compressing & encrypting archive…",
        current=0,
        total=dataset_count,
        bytes_done=0,
        bytes_total=total_plain,
    )

    def _on_written(written: int) -> None:
        _emit_progress(
            stage="encrypting",
            detail="Compressing & encrypting archive…",
            bytes_done=written,
            bytes_total=total_plain,
        )

    sha256 = backup_archive.package_snapshot(
        snapshot, destination, recipient=recipient, on_progress=_on_written, guard_space=guard_space
    )
    if os.geteuid() == 0:
        os.chown(destination, APP_UID, APP_UID)
        os.chown(archives_dir, APP_UID, APP_UID)
    os.chmod(destination, 0o600)
    size = destination.stat().st_size
    return {
        "published_direct": True,
        "size": size,
        "sha256": sha256,
        "release": manifest.get("release", ""),
        "created_at": manifest.get("created_at", ""),
        "dataset_bytes": manifest.get("bytes", 0),
        "dataset_count": len(manifest.get("datasets", {})),
    }


def _safe_child(parent: Path, name: str) -> Path:
    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        raise backup_restore.Rejected(f"Invalid staging path component: {name}")
    target = (parent / name).resolve()
    if target.parent != parent.resolve():
        raise backup_restore.Rejected(f"Path escapes staging directory: {name}")
    return target


def cmd_discard(
    staging_dir: Path,
    *,
    job_id: str | None = None,
    names: list[str] | None = None,
    prune_stale: bool = True,
    archives_dir: Path | None = None,
    unlink_upload: str | None = None,
) -> dict[str, Any]:
    """Clean up staged snapshot/prepared directories and optionally remove a temporary uploaded archive."""
    snapshots = staging_dir / "snapshots"
    snapshots.mkdir(mode=0o700, parents=True, exist_ok=True)
    removed: list[str] = []

    if job_id and BACKUP_ID.fullmatch(job_id):
        snap = snapshots / job_id
        if snap.is_dir() and not snap.is_symlink():
            shutil.rmtree(snap, ignore_errors=True)
            removed.append(job_id)
        (snapshots / f"{job_id}.tar.gz.age").unlink(missing_ok=True)

    for raw in names or []:
        if not (raw.startswith(("prepared-", "safety-", "restore-")) or BACKUP_ID.fullmatch(raw)):
            continue
        target = _safe_child(snapshots, raw)
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, ignore_errors=True)
            removed.append(raw)
        elif target.is_file() or target.is_symlink():
            target.unlink(missing_ok=True)
            removed.append(raw)

    if prune_stale:
        cutoff = time.time() - 3600 * 6
        for entry in snapshots.iterdir():
            if entry.is_symlink():
                continue
            try:
                if entry.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            elif entry.is_file():
                entry.unlink(missing_ok=True)

    if archives_dir is not None and unlink_upload:
        if (
            "/" not in unlink_upload
            and "\\" not in unlink_upload
            and unlink_upload.startswith(".restore-upload-")
            and unlink_upload.endswith(".tar.gz.age")
        ):
            target = (archives_dir / unlink_upload).resolve()
            if target.parent == archives_dir.resolve():
                target.unlink(missing_ok=True)

    return {"removed": removed}


def cmd_verify_restore(
    staging_dir: Path,
    archive_path: Path,
    token: str,
    secret_key_raw: str,
) -> dict[str, Any]:
    """Stream `age -d | tar -x` into `/staging/snapshots/prepared-<token>` and verify tree-v1."""
    if not BACKUP_ID.fullmatch(token):
        raise backup_restore.Rejected("Invalid verification token")
    if not archive_path.is_file():
        raise backup_restore.Rejected("Backup archive file not found")
    key = extract_secret_key(secret_key_raw)

    snapshots = staging_dir / "snapshots"
    snapshots.mkdir(mode=0o700, parents=True, exist_ok=True)

    # Remove older prepared restore directories so only one verified restore stays staged.
    for entry in snapshots.iterdir():
        if entry.name.startswith("prepared-") and entry.name != f"prepared-{token}":
            shutil.rmtree(entry, ignore_errors=True)

    work_dir = snapshots / f"prepared-{token}"
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    extract_dir = work_dir / "extracted"
    extract_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    try:
        archive_size = archive_path.stat().st_size
        _emit_progress(
            stage="decrypting",
            detail="Decrypting and extracting archive…",
            bytes_done=0,
            bytes_total=archive_size,
        )
        # Secret key is passed via an anonymous pipe FD (/dev/fd/N) — never touches disk.
        r_fd, w_fd = os.pipe()
        tar_cmd = [
            _TAR,
            "--extract",
            *backup_archive._tar_compress_flag(),
            "--xattrs",
            "--xattrs-include=*",
            "--acls",
            "--numeric-owner",
            "--same-owner",
            "--same-permissions",
            "--sparse",
            "--file=-",
            "--directory",
            str(extract_dir),
        ]
        try:
            os.write(w_fd, (key + "\n").encode("ascii"))
            os.close(w_fd)
            w_fd = -1
            stop_watch = threading.Event()

            def _watch_extract() -> None:
                while not stop_watch.wait(1.5):
                    extracted = _dir_bytes_fast(extract_dir)
                    _emit_progress(
                        stage="decrypting",
                        detail="Decrypting and extracting archive…",
                        bytes_done=extracted,
                        bytes_total=archive_size,
                    )

            watcher = threading.Thread(target=_watch_extract, daemon=True)
            watcher.start()
            try:
                with (
                    archive_path.open("rb") as src,
                    subprocess.Popen(  # noqa: S603
                        [_AGE, "--decrypt", "--identity", f"/dev/fd/{r_fd}"],
                        stdin=src,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        pass_fds=(r_fd,),
                        env=_ENV,
                    ) as age,
                ):
                    assert age.stdout is not None
                    try:
                        with (
                            age.stdout,
                            subprocess.Popen(  # noqa: S603
                                tar_cmd,
                                stdin=age.stdout,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE,
                                env=_ENV,
                            ) as tar,
                        ):
                            _, tar_err = tar.communicate(timeout=7200)
                            tar_rc = tar.returncode
                    except BaseException:
                        age.kill()
                        raise
                    age_rc = age.wait(timeout=120)
                    if age_rc != 0:
                        raise backup_restore.Rejected(
                            "Could not decrypt archive. Check that your recovery key matches this backup."
                        )
                    if tar_rc != 0:
                        detail = (tar_err or b"").decode("utf-8", "replace").strip().splitlines()
                        hint = detail[-1][:160] if detail else ""
                        raise backup_restore.Rejected(
                            "Encrypted archive did not contain a valid tar.gz snapshot"
                            + (f": {hint}" if hint else "")
                        )
            finally:
                stop_watch.set()
                watcher.join(timeout=2.0)
        finally:
            os.close(r_fd)
            if w_fd >= 0:
                os.close(w_fd)

        manifest_file = extract_dir / "manifest.json"
        if manifest_file.is_file():
            raw_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            snap_id = raw_manifest.get("id", "")
            if not BACKUP_ID.fullmatch(str(snap_id)):
                raise backup_restore.Rejected("Snapshot manifest has an invalid backup ID")
            snap_root = work_dir / snap_id
            extract_dir.rename(snap_root)
        else:
            children = [c for c in extract_dir.iterdir() if c.is_dir() and BACKUP_ID.fullmatch(c.name)]
            if len(children) != 1:
                raise backup_restore.Rejected(
                    "Archive does not contain a recognized Denkzeug format-2 snapshot"
                )
            snap_root = children[0]

        snap_root.chmod(0o700)
        loaded = backup_restore.load_manifest(snap_root)
        datasets_map = loaded["datasets"]
        total_ds = len(datasets_map)
        total_ds_bytes = int(loaded["bytes"])
        checked_bytes = 0
        for idx, (key, expected) in enumerate(sorted(datasets_map.items()), start=1):
            _emit_progress(
                stage="verifying",
                detail=f"Verifying checksum for {key} ({idx}/{total_ds})…",
                current=idx,
                total=total_ds,
                dataset=key,
                bytes_done=checked_bytes,
                bytes_total=total_ds_bytes,
            )
            actual = backup_restore.fingerprint(snap_root / "datasets" / key)
            if actual != expected:
                raise backup_restore.Rejected(f"Dataset checksum mismatch: {key}")
            checked_bytes += int(expected["bytes"])
        manifest = backup_restore.load_manifest(snap_root)
        free_bytes, _ = _staging_space(staging_dir)
        rel_path = str(snap_root.relative_to(staging_dir))
        return {
            "manifest": manifest,
            "snapshot_rel": rel_path,
            "staging_free_bytes": free_bytes,
        }
    except BaseException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise


def cmd_staging_check(staging_dir: Path, snapshot_rel: str | None = None) -> dict[str, Any]:
    """Return current staging free space and optionally verify a staged snapshot directory exists."""
    free_bytes, dev = _staging_space(staging_dir)
    out: dict[str, Any] = {"staging_free_bytes": free_bytes, "staging_device": dev}
    if snapshot_rel:
        candidate = (staging_dir / snapshot_rel).resolve()
        if not candidate.is_relative_to(staging_dir.resolve()):
            raise backup_restore.Rejected("Invalid staged snapshot path")
        out["exists"] = candidate.is_dir() and (candidate / "manifest.json").is_file()
    return out


def cmd_apply(volumes_dir: Path, snapshot_root: Path) -> dict[str, Any]:
    """Replace mounted target volumes with verified snapshot datasets and re-verify fingerprints."""
    manifest = backup_restore.verify(snapshot_root)
    datasets = manifest["datasets"]
    total_ds = len(datasets)
    total_bytes = int(manifest["bytes"])
    done_bytes = 0
    for idx, (key, expected) in enumerate(sorted(datasets.items()), start=1):
        source = snapshot_root / "datasets" / key
        target = volumes_dir / key
        if not target.is_dir():
            raise backup_restore.Rejected(f"Target volume mount missing for dataset: {key}")
        _emit_progress(
            stage="restoring",
            detail=f"Restoring {key} ({idx}/{total_ds})…",
            current=idx,
            total=total_ds,
            dataset=key,
            bytes_done=done_bytes,
            bytes_total=total_bytes,
        )
        _clear_directory(target)
        _rsync_with_progress(
            source,
            target,
            stage="restoring",
            detail=f"Restoring {key} ({idx}/{total_ds})…",
            index=idx,
            total=total_ds,
            dataset=key,
            base_bytes=done_bytes,
            total_bytes=total_bytes,
        )
        _emit_progress(
            stage="verifying",
            detail=f"Verifying restored {key} ({idx}/{total_ds})…",
            current=idx,
            total=total_ds,
            dataset=key,
            bytes_done=done_bytes + int(expected["bytes"]),
            bytes_total=total_bytes,
        )
        actual = backup_restore.fingerprint(target)
        if actual != expected:
            raise backup_restore.Rejected(f"Restored volume failed checksum verification: {key}")
        done_bytes += int(expected["bytes"])
    os.sync()
    return {"restored": sorted(datasets.keys()), "bytes": manifest["bytes"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    inv = sub.add_parser("inventory")
    inv.add_argument("--volumes", type=Path, required=True)
    inv.add_argument("--staging", type=Path, default=None)

    cap = sub.add_parser("capture")
    cap.add_argument("--volumes", type=Path, required=True)
    cap.add_argument("--target", type=Path, required=True)
    cap.add_argument("--meta", type=Path, default=None)
    cap.add_argument("--meta-json", default=None)
    cap.add_argument("--guard-space", action="store_true")

    pkg = sub.add_parser("package")
    pkg.add_argument("--staging", type=Path, required=True)
    pkg.add_argument("--archives", type=Path, required=True)
    pkg.add_argument("--job-id", required=True)
    pkg.add_argument("--recipient", required=True)
    pkg.add_argument("--guard-space", action="store_true")

    dsc = sub.add_parser("discard")
    dsc.add_argument("--staging", type=Path, required=True)
    dsc.add_argument("--job-id", default=None)
    dsc.add_argument("--name", action="append", default=[])
    dsc.add_argument("--no-prune", action="store_true")
    dsc.add_argument("--archives", type=Path, default=None)
    dsc.add_argument("--unlink-upload", default=None)

    ver = sub.add_parser("verify-restore")
    ver.add_argument("--staging", type=Path, required=True)
    ver.add_argument("--archive", type=Path, required=True)
    ver.add_argument("--token", required=True)
    ver.add_argument("--key-file", type=Path, default=None)

    chk = sub.add_parser("staging-check")
    chk.add_argument("--staging", type=Path, required=True)
    chk.add_argument("--snapshot-rel", default=None)

    app = sub.add_parser("apply")
    app.add_argument("--volumes", type=Path, required=True)
    app.add_argument("--snapshot", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "inventory":
            out = cmd_inventory(args.volumes, args.staging)
        elif args.cmd == "capture":
            if args.meta_json is not None:
                meta = json.loads(args.meta_json)
            elif args.meta is not None:
                meta = json.loads(args.meta.read_text(encoding="utf-8"))
            else:
                meta = json.loads(sys.stdin.read())
            try:
                out = cmd_capture(args.volumes, args.target, meta, guard_space=args.guard_space)
            except Exception:
                # Free partial snapshot space before the broker restarts writers.
                if args.guard_space and args.target.is_dir():
                    shutil.rmtree(args.target)
                raise
        elif args.cmd == "package":
            out = cmd_package(
                args.staging, args.archives, args.job_id, args.recipient, guard_space=args.guard_space
            )
        elif args.cmd == "discard":
            out = cmd_discard(
                args.staging,
                job_id=args.job_id,
                names=args.name,
                prune_stale=not args.no_prune,
                archives_dir=args.archives,
                unlink_upload=args.unlink_upload,
            )
        elif args.cmd == "verify-restore":
            if args.key_file is not None:
                try:
                    secret_raw = args.key_file.read_text(encoding="utf-8")
                finally:
                    args.key_file.unlink(missing_ok=True)
            else:
                secret_raw = sys.stdin.read()
            out = cmd_verify_restore(args.staging, args.archive, args.token, secret_raw)
        elif args.cmd == "staging-check":
            out = cmd_staging_check(args.staging, args.snapshot_rel)
        else:
            out = cmd_apply(args.volumes, args.snapshot)
    except Exception as exc:  # noqa: BLE001 -- structured helper error reporting
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, **out}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

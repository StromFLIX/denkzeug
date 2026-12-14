"""Compose-native backup & restore engine scoped strictly to its own Compose project.

Key invariants:
- Never touches containers or volumes belonging to any other `com.docker.compose.project`
  on a shared Docker host (such as staging + production sharing one Hetzner server).
- Never relies on host `/var/lib/docker/volumes/.../_data` paths; all volume reads and
  writes happen via short-lived helper containers running this exact image with
  `--network=none` and explicit volume mounts.
- Produces standard format-2 snapshots (manifest.json + tree-v1 fingerprints) packaged
  as `.tar.gz.age` archives compatible with offline `scripts/backup_restore.py`.
- Supports safe in-UI restore: decrypts and fully verifies BEFORE stopping any service,
  creates an automatic pre-restore safety snapshot, swaps volumes atomically with
  verification, and automatically rolls back to the safety snapshot on any copy error.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess  # noqa: S404 -- fixed docker/age/tar tools; no shell
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, Literal

from scripts import backup_restore as restore
from scripts import staging_refresh_host as storage

try:
    from services.backup import backup_archive
except ImportError:  # pragma: no cover -- local dev import fallback
    from nautionette_backend import backup_archive  # type: ignore[no-redef]

LOG = logging.getLogger("denkzeug.backup")

APP_UID = 10001
STOP_FOR_CAPTURE = (
    "docker-broker",
    "worker",
    "agentgateway",
    "workflow-mcp",
    "temporal",
    "maxio",
    "postgres",
)
START_AFTER_CAPTURE = (
    "postgres",
    "temporal",
    "maxio",
    "workflow-mcp",
    "agentgateway",
    "worker",
    "docker-broker",
)
STOP_FOR_RESTORE = (*STOP_FOR_CAPTURE, "backend")
START_AFTER_RESTORE = (*START_AFTER_CAPTURE, "backend")
CAPTURE_SERVICES = frozenset((*STOP_FOR_CAPTURE, "backend"))
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
BACKUP_ID = re.compile(r"[0-9a-f]{32}")
AGE_SECRET_LINE = re.compile(r"^AGE-SECRET-KEY-1[QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L]{58}$")
NO_RESTART = "no"
JOURNAL = "live-capture.json"
RESTORE_STATUS = "restore-status.json"
ARCHIVE_META_SUFFIX = ".json"
_AGE = "/usr/bin/age"
_TAR = "/usr/bin/tar"
_DOCKER = "/usr/bin/docker"
_TOOL_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}


@dataclass
class SelfIdentity:
    container_id: str
    image: str
    project: str
    staging_volume: str
    archives_volume: str
    control_volume: str


@dataclass
class StackTopology:
    project: str
    environment: str
    release: str
    postgres_image: str
    members: dict[str, dict[str, Any]]
    core_volumes: dict[str, str]
    dynamic_volumes: dict[str, dict[str, str]]
    protected_networks: set[str]


def _docker(*args: str, timeout: int = 180) -> str:
    try:
        result = subprocess.run(  # noqa: S603
            [_DOCKER, "--host", "unix:///var/run/docker.sock", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_TOOL_ENV,
        )
    except subprocess.TimeoutExpired as exc:
        raise restore.Rejected(f"Docker command timed out ({args[0]})") from exc
    except subprocess.CalledProcessError as exc:
        # Never leak container env/secrets; surface only sanitized command failure.
        stderr = (exc.stderr or "").strip().splitlines()
        hint = stderr[-1][:180] if stderr else f"exit {exc.returncode}"
        if "password" in hint.lower() or "token" in hint.lower() or "secret" in hint.lower():
            hint = f"exit {exc.returncode}"
        raise restore.Rejected(f"Docker {args[0]} failed: {hint}") from exc
    return result.stdout.strip()


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        json.dump(data, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return None


def _restart_policy(row: dict[str, Any]) -> str:
    policy = row["HostConfig"]["RestartPolicy"]
    name = policy.get("Name") or ""
    retries = int(policy.get("MaximumRetryCount") or 0)
    if name == "on-failure" and retries:
        return f"on-failure:{retries}"
    return name if name else NO_RESTART


def _running(row: dict[str, Any]) -> bool:
    state = row["State"]
    return state.get("Status") == "running" and state.get("Running") is True and not state.get("Paused")


def _healthy(row: dict[str, Any]) -> bool:
    health = row["State"].get("Health", {}).get("Status", "healthy")
    return _running(row) and health == "healthy"


def _mount(row: dict[str, Any], target: str) -> dict[str, Any]:
    matches = [m for m in row.get("Mounts", []) if m.get("Destination") == target]
    if len(matches) != 1:
        raise restore.Rejected(f"Expected unique mount at {target}")
    return matches[0]


def _rows() -> list[dict[str, Any]]:
    """Snapshot Docker container inventory, tolerating short-lived containers that vanish mid-inspect."""
    for _ in range(5):
        ids = _docker("ps", "-aq", "--no-trunc").split()
        if not ids:
            return []
        try:
            return json.loads(_docker("inspect", *ids))
        except restore.Rejected:
            # An ephemeral container (e.g. an agent sandbox or healthcheck helper on a
            # shared Docker host) can be removed between `ps` and `inspect`.
            current = _docker("ps", "-aq", "--no-trunc").split()
            if set(ids).issubset(current):
                raise
            time.sleep(0.1)
    raise restore.Rejected("Docker container inventory did not stabilize")


def _inspect_one(cid: str) -> dict[str, Any]:
    rows = json.loads(_docker("inspect", cid))
    if len(rows) != 1:
        raise restore.Rejected("Docker container identity changed")
    return rows[0]


def _dynamic_prefixes(namespace: str) -> tuple[str, ...]:
    ns = hashlib.sha256(namespace.encode()).hexdigest()[:12]
    return tuple(f"{prefix}{ns}-" for prefix in restore.DYNAMIC_PREFIXES)


def _extract_secret_key(raw: str) -> str:
    """Extract and validate a single native age secret key line (supports full key files)."""
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if AGE_SECRET_LINE.fullmatch(stripped):
            return stripped
    raise restore.Rejected("Enter a valid AGE-SECRET-KEY-1… recovery key.")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


class ComposeBackupEngine:
    """Container-native capture, archive store, and safe in-place restore engine."""

    def __init__(
        self,
        *,
        base_dir: Path,
        control_dir: Path,
        archives_dir: Path,
        project_override: str | None = None,
    ) -> None:
        self.base_dir = base_dir
        self.control_dir = control_dir
        self.archives_dir = archives_dir
        self.snapshots_dir = base_dir / "snapshots"
        self.state_dir = base_dir / "state"
        self._project_override = project_override
        self._lock_path = self.state_dir / "engine.lock"
        self._self_cache: SelfIdentity | None = None
        self._restore_thread: threading.Thread | None = None

        for directory in (self.base_dir, self.snapshots_dir, self.state_dir, self.archives_dir):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    # ------------------------------------------------------------------ setup

    def provision_control(self) -> None:
        """Ensure the shared backend control directory and phase file exist with 10001 ownership."""
        self.control_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        phase_path = self.control_dir / "phase"
        if not os.path.lexists(phase_path):
            with phase_path.open("xb") as stream:
                stream.write(b"open")
                stream.flush()
                os.fsync(stream.fileno())
            os.chown(phase_path, APP_UID, APP_UID)
        os.chown(self.control_dir, APP_UID, APP_UID)
        os.chmod(self.control_dir, 0o700)

        # Ensure archives dir is readable/writable by backend uid 10001 as well
        # (only encrypted .tar.gz.age files and public JSON metadata live here).
        os.chown(self.archives_dir, APP_UID, APP_UID)
        os.chmod(self.archives_dir, 0o700)

    def _discover_self(self) -> SelfIdentity:
        if self._self_cache is not None:
            return self._self_cache
        hostname = os.environ.get("HOSTNAME", "").strip()
        row: dict[str, Any] | None = None
        if hostname:
            try:
                row = _inspect_one(hostname)
            except restore.Rejected:
                row = None
        if row is None:
            # Fallback: find our own container by service label + project env
            for candidate in _rows():
                labels = storage.labels(candidate)
                if labels.get("com.docker.compose.service") == "backup":
                    if (
                        not self._project_override
                        or labels.get(restore.PROJECT_LABEL) == self._project_override
                    ):
                        row = candidate
                        break
        if row is None:
            raise restore.Rejected("Could not inspect backup service container identity")

        labels = storage.labels(row)
        project = self._project_override or labels.get(restore.PROJECT_LABEL, "")
        if not restore.matches(restore.PROJECT, project):
            raise restore.Rejected("Backup service is missing a valid Compose project label")

        staging_mount = _mount(row, str(self.base_dir))
        archives_mount = _mount(row, str(self.archives_dir))
        control_mount = _mount(row, str(self.control_dir))
        for mount in (staging_mount, archives_mount, control_mount):
            if mount.get("Type") != "volume" or not mount.get("Name"):
                raise restore.Rejected(f"Backup mount {mount.get('Destination')} must be a named volume")

        self._self_cache = SelfIdentity(
            container_id=row["Id"],
            image=row["Image"],
            project=project,
            staging_volume=staging_mount["Name"],
            archives_volume=archives_mount["Name"],
            control_volume=control_mount["Name"],
        )
        return self._self_cache

    @contextmanager
    def _exclusive_lock(self) -> Generator[None]:
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._lock_path.open("a+") as lock_file:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise restore.Rejected("Another backup or restore operation is already running") from None
            try:
                yield
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

    # ---------------------------------------------------------------- topology

    def _topology(self) -> tuple[StackTopology, list[dict[str, Any]]]:
        me = self._discover_self()
        rows = _rows()
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            labels = storage.labels(row)
            if labels.get(restore.PROJECT_LABEL) != me.project:
                continue
            if labels.get("com.docker.compose.oneoff", "false").lower() == "true":
                continue
            svc = storage.service(row)
            if svc in CAPTURE_SERVICES:
                groups[svc].append(row)

        if set(groups) != CAPTURE_SERVICES or any(
            len(rs) != 1 and svc != "worker" for svc, rs in groups.items()
        ):
            missing = sorted(CAPTURE_SERVICES - set(groups))
            raise restore.Rejected(
                f"Expected one complete Compose stack for project {me.project}"
                + (f" (missing: {', '.join(missing)})" if missing else "")
            )

        members = {r["Id"]: r for rs in groups.values() for r in rs}
        backend = groups["backend"][0]
        settings = storage.env(backend)
        environment = settings.get("APP_ENVIRONMENT", "production")
        release = settings.get("APP_RELEASE_TAG") or settings.get("APP_VERSION") or "dev"

        core_volumes: dict[str, str] = {}
        for key, (svc, dest) in storage.DATASETS.items():
            mount = _mount(groups[svc][0], dest)
            if mount.get("Type") != "volume" or mount.get("RW") is not True:
                raise restore.Rejected(f"Dataset {key} must be a writable named volume")
            core_volumes[key] = mount["Name"]
        if len(set(core_volumes.values())) != len(restore.CORE):
            raise restore.Rejected("Core datasets unexpectedly share a volume")

        namespace = core_volumes["workflows"]
        registered = set(_docker("volume", "ls", "-q").splitlines())
        labeled = set(
            _docker("volume", "ls", "-q", "--filter", f"label={restore.DEPLOYMENT}={namespace}").splitlines()
        )
        prefixes = _dynamic_prefixes(namespace)
        dynamic_names = sorted(labeled | {n for n in registered if n.startswith(prefixes)})
        dynamic_volumes: dict[str, dict[str, str]] = {}
        if dynamic_names:
            inspected = json.loads(_docker("volume", "inspect", *dynamic_names))
            for item in inspected:
                vname = item["Name"]
                vlabels = item.get("Labels") or {}
                if restore.dynamic_labels(vname, vlabels, namespace) and vname not in restore.CORE:
                    dynamic_volumes[vname] = vlabels

        pg_image = groups["postgres"][0]["Image"]
        protected_networks = set(groups["postgres"][0]["NetworkSettings"]["Networks"])

        return (
            StackTopology(
                project=me.project,
                environment=environment,
                release=release,
                postgres_image=pg_image,
                members=members,
                core_volumes=core_volumes,
                dynamic_volumes=dynamic_volumes,
                protected_networks=protected_networks,
            ),
            rows,
        )

    def _assert_no_foreign_writers(self, top: StackTopology, rows: list[dict[str, Any]]) -> None:
        me = self._discover_self()
        protected_names = set(top.core_volumes.values()) | set(top.dynamic_volumes)
        workflow_ns = top.core_volumes["workflows"]
        for row in rows:
            cid = row["Id"]
            if cid in top.members or cid == me.container_id:
                continue
            if row["State"]["Status"] == "exited" and _restart_policy(row) == NO_RESTART:
                continue
            labels = storage.labels(row)
            if (
                labels.get("denkzeug.backup.helper") == "true"
                and labels.get(restore.PROJECT_LABEL) == top.project
            ):
                continue
            if labels.get(restore.DEPLOYMENT) == workflow_ns:
                raise restore.Rejected("An agent container for this instance is still running")
            if labels.get(restore.PROJECT_LABEL) == top.project and storage.service(row) == "temporal-schema":
                raise restore.Rejected("A Temporal schema migration container is still running")
            for mount in row.get("Mounts", []):
                if mount.get("Name") in protected_names:
                    raise restore.Rejected(
                        f"Another running container ({row.get('Name', cid[:12])}) mounts a stack data volume"
                    )

    def _verify_backend_admission(self, job_id: str, *, leases: bool) -> None:
        phase = (self.control_dir / "phase").read_bytes()
        if phase != b"read-only":
            raise restore.Rejected("Backend has not entered read-only admission")
        job_raw = (self.control_dir / "job.json").read_bytes()
        job = json.loads(job_raw)
        if job.get("id") != job_id or (leases and job.get("status") != "capturing"):
            raise restore.Rejected("Backend admission belongs to another job or phase")
        if leases:
            for name in ("coordinator.lock", "work.lock", "mutation.lock"):
                fd = os.open(
                    self.control_dir / name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                )
                try:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    raise restore.Rejected(f"Backend has not acquired exclusive lease {name}")
                finally:
                    os.close(fd)

    # ------------------------------------------------------------ helper runner

    def _run_helper(
        self,
        subcommand: Literal["inventory", "capture", "apply"],
        *,
        volume_map: dict[str, str],
        readonly: bool,
        extra_args: list[str] | None = None,
        timeout: int = 7200,
    ) -> dict[str, Any]:
        me = self._discover_self()
        cmd = [
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--label",
            f"com.docker.compose.project={me.project}",
            "--label",
            "com.docker.compose.oneoff=True",
            "--label",
            "denkzeug.backup.helper=true",
            "--mount",
            f"type=volume,source={me.staging_volume},target=/staging",
        ]
        for key, vol_name in sorted(volume_map.items()):
            opt = f"type=volume,source={vol_name},target=/volumes/{key}"
            if readonly:
                opt += ",readonly"
            cmd.extend(["--mount", opt])
        cmd.extend(
            [
                me.image,
                "python",
                "-m",
                "services.backup.volume_helper",
                subcommand,
                "--volumes",
                "/volumes",
                *(extra_args or []),
            ]
        )
        try:
            proc = subprocess.run(  # noqa: S603
                [_DOCKER, "--host", "unix:///var/run/docker.sock", *cmd],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=_TOOL_ENV,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise restore.Rejected(f"Volume helper timed out during {subcommand}") from exc
        if proc.returncode != 0:
            err_msg = f"Volume {subcommand} failed"
            for line in reversed(proc.stderr.splitlines()):
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict) and parsed.get("error"):
                        err_msg = str(parsed["error"])
                        break
                except ValueError:
                    continue
            raise restore.Rejected(err_msg)
        try:
            payload = json.loads(proc.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError) as exc:
            raise restore.Rejected(f"Invalid response from volume helper during {subcommand}") from exc
        if not payload.get("ok"):
            raise restore.Rejected(str(payload.get("error") or f"Volume {subcommand} failed"))
        return payload

    def _check_postgres_shutdown_in_volume(self, pg_subpath: str, pg_image: str) -> None:
        """Verify pg_control reports 'shut down' using the exact PostgreSQL image."""
        me = self._discover_self()
        output = _docker(
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--cap-add=DAC_READ_SEARCH",
            "--security-opt=no-new-privileges",
            "--env",
            "LC_ALL=C",
            "--entrypoint",
            "pg_controldata",
            "--mount",
            f"type=volume,source={me.staging_volume},target=/staging,readonly",
            pg_image,
            f"/staging/{pg_subpath}",
            timeout=120,
        )
        fields = dict(line.split(":", 1) for line in output.splitlines() if ":" in line)
        if fields.get("Database cluster state", "").strip() != "shut down":
            raise restore.Rejected("PostgreSQL control file does not report a clean primary shutdown")

    # ------------------------------------------------------------ stack control

    def _stop_services(self, top: StackTopology, order: tuple[str, ...]) -> list[dict[str, Any]]:
        recorded: list[dict[str, Any]] = []
        for svc in order:
            for cid, row in top.members.items():
                if storage.service(row) != svc:
                    continue
                recorded.append(
                    {
                        "id": cid,
                        "service": svc,
                        "restart": _restart_policy(row),
                        "grace": max(90, int(row["Config"].get("StopTimeout") or 0)),
                    }
                )
        # Persist journal before mutating any container.
        _write_json(
            self.state_dir / JOURNAL,
            {"project": top.project, "phase": "stopping", "services": recorded, "updated_at": time.time()},
        )
        try:
            for item in recorded:
                _docker("update", "--restart=no", item["id"])
            for item in recorded:
                row = _inspect_one(item["id"])
                if _running(row):
                    grace = 60 if item["service"] == "backend" else item["grace"]
                    if item["service"] == "backend":
                        # First SIGTERM starts drain; a second SIGTERM after a brief pause
                        # expedites Uvicorn's DrainingServer shutdown so restore does not wait
                        # for the 3600s chat-drain window or hit SIGKILL (exit 137).
                        _docker("kill", "--signal=SIGTERM", item["id"], timeout=30)
                        time.sleep(1.5)
                    _docker("stop", "--time", str(grace), item["id"], timeout=grace + 45)
                after = _inspect_one(item["id"])
                if after["State"].get("Running"):
                    raise restore.Rejected(f"Service {item['service']} did not stop cleanly")
                if after["State"].get("ExitCode") == 137:
                    raise restore.Rejected(f"Service {item['service']} was force-killed (SIGKILL)")
            return recorded
        except BaseException:
            # Never leave services partially stopped or with restart=no when stopping aborts!
            try:
                restart_order = START_AFTER_RESTORE if "backend" in order else START_AFTER_CAPTURE
                self._start_services(recorded, restart_order, wait_healthy=True)
            except Exception:  # noqa: BLE001
                LOG.exception("Failed to restart services after partial stop failure")
            raise

    def _start_services(
        self, recorded: list[dict[str, Any]], order: tuple[str, ...], *, wait_healthy: bool = True
    ) -> None:
        by_svc: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in recorded:
            by_svc[item["service"]].append(item)

        errors: list[str] = []
        for svc in order:
            for item in by_svc.get(svc, []):
                try:
                    # Skip containers that no longer exist (e.g., recreated by a Coolify deploy).
                    try:
                        current = _inspect_one(item["id"])
                    except restore.Rejected:
                        LOG.warning("Skipping missing container %s (%s) during restart", item["id"][:12], svc)
                        continue
                    if not _running(current):
                        _docker("start", item["id"], timeout=120)
                    if wait_healthy and svc in {"postgres", "temporal", "maxio", "backend"}:
                        deadline = time.monotonic() + 180
                        while time.monotonic() < deadline:
                            state = _inspect_one(item["id"])
                            if _healthy(state):
                                break
                            if not _running(state):
                                raise restore.Rejected(f"Service {svc} exited during startup")
                            time.sleep(1.5)
                        else:
                            raise restore.Rejected(f"Service {svc} did not become healthy in time")
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{svc}: {exc}")
                finally:
                    try:
                        _docker("update", f"--restart={item['restart']}", item["id"])
                    except Exception:  # noqa: BLE001
                        LOG.warning("Could not restore restart policy for %s (%s)", item["id"][:12], svc)

        if errors:
            raise restore.Rejected("Could not restart all services: " + "; ".join(errors))
        (self.state_dir / JOURNAL).unlink(missing_ok=True)

    # -------------------------------------------------------------- public API

    def recover_on_startup(self) -> None:
        """If the backup container itself restarted mid-capture/restore, bring stopped services back."""
        journal = _read_json(self.state_dir / JOURNAL)
        if not journal:
            return
        LOG.warning("Recovering interrupted backup/restore journal for project %s", journal.get("project"))
        services = journal.get("services") or []
        try:
            self._start_services(services, START_AFTER_RESTORE, wait_healthy=True)
        except Exception:  # noqa: BLE001
            LOG.exception("Startup recovery had errors; clearing stale journal if stack is recreated")
            (self.state_dir / JOURNAL).unlink(missing_ok=True)

    def inventory(self) -> dict[str, Any]:
        with self._exclusive_lock():
            if (self.state_dir / JOURNAL).exists():
                raise restore.Rejected("An interrupted backup or restore requires recovery")
            top, rows = self._topology()
            self._assert_no_foreign_writers(top, rows)
            if not all(_running(row) for row in top.members.values()):
                raise restore.Rejected("All stack services must be running before backup")
            volume_map = {**top.core_volumes, **{name: name for name in top.dynamic_volumes}}
            result = self._run_helper("inventory", volume_map=volume_map, readonly=True, timeout=600)
            space = os.statvfs(self.snapshots_dir)
            return {
                "datasets": result["datasets"],
                "available_bytes": space.f_bavail * space.f_frsize,
                "staging_device": self.snapshots_dir.stat().st_dev,
                "release": top.release,
                "environment": top.environment,
                "project": top.project,
            }

    def capture(self, job_id: str) -> dict[str, Any]:
        if not BACKUP_ID.fullmatch(job_id):
            raise restore.Rejected("Invalid backup job ID")
        with self._exclusive_lock():
            if (self.state_dir / JOURNAL).exists():
                raise restore.Rejected("An interrupted backup or restore requires recovery")
            self._verify_backend_admission(job_id, leases=True)
            top, rows = self._topology()
            self._assert_no_foreign_writers(top, rows)

            recorded = self._stop_services(top, STOP_FOR_CAPTURE)
            try:
                self._verify_backend_admission(job_id, leases=True)
                snap_rel = f"snapshots/{job_id}"
                snap_path = self.snapshots_dir / job_id
                if snap_path.exists():
                    shutil.rmtree(snap_path)
                meta_file = self.snapshots_dir / f".meta-{job_id}.json"
                meta = {
                    "id": job_id,
                    "app": top.project,
                    "environment": top.environment,
                    "release": top.release,
                    "created_at": datetime.now(UTC).isoformat(),
                    "core": top.core_volumes,
                    "dynamic": top.dynamic_volumes,
                    "postgres_image": top.postgres_image,
                }
                _write_json(meta_file, meta)
                try:
                    volume_map = {**top.core_volumes, **{name: name for name in top.dynamic_volumes}}
                    res = self._run_helper(
                        "capture",
                        volume_map=volume_map,
                        readonly=True,
                        extra_args=[
                            "--target",
                            f"/staging/{snap_rel}",
                            "--meta",
                            f"/staging/snapshots/{meta_file.name}",
                        ],
                    )
                finally:
                    meta_file.unlink(missing_ok=True)
                self._check_postgres_shutdown_in_volume(
                    f"{snap_rel}/datasets/postgres-data", top.postgres_image
                )
                self._verify_backend_admission(job_id, leases=True)
                return {"manifest": res["manifest"]}
            except BaseException:
                # Try to bring services back immediately before propagating error.
                try:
                    self._start_services(recorded, START_AFTER_CAPTURE, wait_healthy=True)
                except Exception:  # noqa: BLE001
                    LOG.exception("Failed to restart services after capture error")
                raise

    def release(self) -> None:
        with self._exclusive_lock():
            journal = _read_json(self.state_dir / JOURNAL)
            if not journal:
                return
            self._start_services(journal.get("services") or [], START_AFTER_CAPTURE, wait_healthy=True)

    def package_direct(self, job_id: str, recipient: str) -> dict[str, Any]:
        """Encrypt sealed snapshot directly into `archives_dir` (zero duplicate copies or socket I/O)."""
        if not BACKUP_ID.fullmatch(job_id):
            raise restore.Rejected("Invalid backup job ID")
        snapshot = self.snapshots_dir / job_id
        if not snapshot.is_dir():
            raise restore.Rejected("Sealed snapshot not found")
        manifest = _read_json(snapshot / "manifest.json") or {}
        destination = self.archives_dir / f"denkzeug-{job_id}.tar.gz.age"
        destination.unlink(missing_ok=True)
        sha256 = backup_archive.package_snapshot(snapshot, destination, recipient=recipient)
        os.chown(destination, APP_UID, APP_UID)
        os.chmod(destination, 0o600)
        size = destination.stat().st_size
        return {
            "ok": True,
            "published_direct": True,
            "size": size,
            "sha256": sha256,
            "release": manifest.get("release", ""),
            "created_at": manifest.get("created_at", ""),
            "dataset_bytes": manifest.get("bytes", 0),
            "dataset_count": len(manifest.get("datasets", {})),
        }

    def package_to_stream(self, job_id: str, recipient: str, output: BinaryIO) -> dict[str, Any]:
        """Encrypt sealed snapshot and stream length-prefixed ciphertext to caller."""
        if not BACKUP_ID.fullmatch(job_id):
            raise restore.Rejected("Invalid backup job ID")
        snapshot = self.snapshots_dir / job_id
        if not snapshot.is_dir():
            raise restore.Rejected("Sealed snapshot not found")
        manifest = _read_json(snapshot / "manifest.json") or {}
        archive = self.snapshots_dir / f"{job_id}.tar.gz.age"
        archive.unlink(missing_ok=True)
        try:
            sha256 = backup_archive.package_snapshot(snapshot, archive, recipient=recipient)
            size = archive.stat().st_size
            reply = {
                "ok": True,
                "size": size,
                "sha256": sha256,
                "release": manifest.get("release", ""),
                "created_at": manifest.get("created_at", ""),
                "dataset_bytes": manifest.get("bytes", 0),
                "dataset_count": len(manifest.get("datasets", {})),
            }
            output.write(json.dumps(reply).encode("utf-8") + b"\n")
            output.write(size.to_bytes(8))
            with archive.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    output.write(chunk)
            output.flush()
            return reply
        finally:
            archive.unlink(missing_ok=True)

    def discard(self, job_id: str) -> None:
        if not BACKUP_ID.fullmatch(job_id):
            return
        with self._exclusive_lock():
            snap = self.snapshots_dir / job_id
            if snap.is_dir() and not snap.is_symlink():
                shutil.rmtree(snap)
            (self.snapshots_dir / f"{job_id}.tar.gz.age").unlink(missing_ok=True)
            self._prune_old_staging(keep=None)

    def _prune_old_staging(self, keep: str | None) -> None:
        cutoff = time.time() - 3600 * 6
        for entry in self.snapshots_dir.iterdir():
            if entry.is_symlink():
                continue
            try:
                if entry.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            if entry.name == keep:
                continue
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            elif entry.is_file():
                entry.unlink(missing_ok=True)

    # ---------------------------------------------------------- in-UI restore!

    def _decrypt_and_verify(
        self, archive_path: Path, secret_key: str, *, work_dir: Path
    ) -> tuple[Path, dict[str, Any]]:
        """Stream `age --decrypt | tar --extract` (no intermediate .tar.gz on disk) and verify."""
        key = _extract_secret_key(secret_key)
        extract_dir = work_dir / "extracted"
        extract_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        # Stream ciphertext -> age --decrypt -> tar --extract (zero intermediate tarball!).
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
            with (
                archive_path.open("rb") as src,
                subprocess.Popen(  # noqa: S603
                    [_AGE, "--decrypt", "--identity", f"/dev/fd/{r_fd}"],
                    stdin=src,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    pass_fds=(r_fd,),
                    env=_TOOL_ENV,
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
                            env=_TOOL_ENV,
                        ) as tar,
                    ):
                        _, tar_err = tar.communicate(timeout=7200)
                        tar_rc = tar.returncode
                except BaseException:
                    age.kill()
                    raise
                age_rc = age.wait(timeout=120)
                if age_rc != 0:
                    raise restore.Rejected(
                        "Could not decrypt archive. Check that your recovery key matches this backup."
                    )
                if tar_rc != 0:
                    detail = (tar_err or b"").decode("utf-8", "replace").strip().splitlines()
                    hint = detail[-1][:160] if detail else ""
                    raise restore.Rejected(
                        "Encrypted archive did not contain a valid tar.gz snapshot"
                        + (f": {hint}" if hint else "")
                    )
        finally:
            os.close(r_fd)
            if w_fd >= 0:
                os.close(w_fd)

        # Resolve manifest root (either extract_dir itself or single child <32-hex>)
        manifest_file = extract_dir / "manifest.json"
        if manifest_file.is_file():
            raw_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            snap_id = raw_manifest.get("id", "")
            if not BACKUP_ID.fullmatch(str(snap_id)):
                raise restore.Rejected("Snapshot manifest has an invalid backup ID")
            snap_root = work_dir / snap_id
            extract_dir.rename(snap_root)
        else:
            children = [c for c in extract_dir.iterdir() if c.is_dir() and BACKUP_ID.fullmatch(c.name)]
            if len(children) != 1:
                raise restore.Rejected("Archive does not contain a recognized Denkzeug format-2 snapshot")
            snap_root = children[0]

        # Enforce root-only 0700 on snapshot root (tar archives packed from `.` preserve `.` permissions)
        snap_root.chmod(0o700)
        manifest = restore.verify(snap_root)
        return snap_root, manifest

    def _preflight_restore(
        self,
        snap_root: Path,
        manifest: dict[str, Any],
        top: StackTopology,
        *,
        require_safety_headroom: bool = True,
    ) -> dict[str, Any]:
        # Check PostgreSQL major version compatibility (physical PG data must match major version).
        pg_major = manifest["postgres"]["major"]
        pg_out = _docker(
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--entrypoint",
            "pg_controldata",
            top.postgres_image,
            "--version",
            timeout=60,
        )
        match = re.search(r"\b(\d+)\.", pg_out)
        running_major = match.group(1) if match else ""
        if running_major and running_major != pg_major:
            raise restore.Rejected(
                f"PostgreSQL major version mismatch (backup is PG {pg_major}, instance is PG {running_major})"
            )

        # Verify pg_control clean shutdown using the running PG image
        rel = snap_root.relative_to(self.base_dir)
        self._check_postgres_shutdown_in_volume(f"{rel}/datasets/postgres-data", top.postgres_image)

        # Check free disk headroom for an automatic pre-restore safety snapshot.
        space = os.statvfs(self.snapshots_dir)
        free = space.f_bavail * space.f_frsize
        needed = int(manifest["bytes"]) + 256 * 1024 * 1024
        safety_fits = free >= needed
        if require_safety_headroom and not safety_fits:
            raise restore.Rejected(
                "Not enough free space on the backup staging volume for a pre-restore safety snapshot "
                f"(need {needed // (1024 * 1024)} MiB, have {free // (1024 * 1024)} MiB). "
                "Free disk space or choose to skip the safety snapshot."
            )
        return {
            "safety_snapshot_fits": safety_fits,
            "staging_free_bytes": free,
            "safety_needed_bytes": needed,
        }

    def _cleanup_prepared_verify(self, keep_token: str | None = None) -> None:
        """Remove stale prepared restore directories (only one verified restore stays staged at a time)."""
        for entry in self.snapshots_dir.iterdir():
            if not entry.name.startswith("prepared-"):
                continue
            token = entry.name.removeprefix("prepared-")
            if token == keep_token:
                continue
            shutil.rmtree(entry, ignore_errors=True)

    def _prepare_restore_preview(
        self,
        archive_path: Path,
        secret_key: str,
        *,
        work_dir: Path,
        token: str,
        source_upload: str | None = None,
    ) -> dict[str, Any]:
        top, rows = self._topology()
        self._assert_no_foreign_writers(top, rows)
        snap_root, manifest = self._decrypt_and_verify(archive_path, secret_key, work_dir=work_dir)
        space_info = self._preflight_restore(snap_root, manifest, top, require_safety_headroom=False)
        preview = {
            "id": manifest["id"],
            "created_at": manifest["created_at"],
            "release": manifest["release"],
            "environment": manifest["environment"],
            "bytes": manifest["bytes"],
            "datasets": sorted(manifest["datasets"].keys()),
            "postgres_major": manifest["postgres"]["major"],
            "same_environment": manifest["environment"] == top.environment,
            "same_release": manifest["release"] == top.release,
            "verify_token": token,
            **space_info,
        }
        _write_json(
            work_dir / "prepared.json",
            {
                "token": token,
                "snap_root": str(snap_root),
                "manifest": manifest,
                "preview": preview,
                "source_upload": source_upload,
                "created_at": time.time(),
            },
        )
        return preview

    def verify_archive(self, archive_path: Path, secret_key: str) -> dict[str, Any]:
        """Synchronous verification helper (kept for unit tests / small archives)."""
        if not archive_path.is_file():
            raise restore.Rejected("Backup archive file not found")
        with self._exclusive_lock():
            self._cleanup_prepared_verify()
            token = hashlib.sha256(f"{archive_path.name}-{time.time_ns()}".encode()).hexdigest()[:32]
            work = self.snapshots_dir / f"prepared-{token}"
            work.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                return self._prepare_restore_preview(archive_path, secret_key, work_dir=work, token=token)
            except BaseException:
                shutil.rmtree(work, ignore_errors=True)
                raise

    def start_verify_async(
        self,
        archive_path: Path,
        secret_key: str,
        *,
        source_upload: str | None = None,
    ) -> dict[str, Any]:
        """Start non-blocking background decrypt + verify (proxy-safe for 20 GB+ archives)."""
        if not archive_path.is_file():
            raise restore.Rejected("Backup archive file not found")
        # Validate key syntax synchronously so obvious typos fail immediately (422).
        key = _extract_secret_key(secret_key)
        with self._exclusive_lock():
            if (self.state_dir / JOURNAL).exists():
                raise restore.Rejected("Another backup or restore needs recovery first")
            current = _read_json(self.state_dir / RESTORE_STATUS) or {}
            if current.get("status") in {"verifying", "applying"}:
                raise restore.Rejected("A restore verification or restore is already in progress")
            self._cleanup_prepared_verify()
            token = hashlib.sha256(f"{archive_path.name}-{time.time_ns()}".encode()).hexdigest()[:32]
            self._set_restore_status(
                id=token,
                backup_id=None,
                release=None,
                status="verifying",
                stage="decrypting",
                message="Decrypting and verifying archive checksums…",
                started_at=time.time(),
                finished_at=None,
                error="",
                preview=None,
            )

        def _worker() -> None:
            work = self.snapshots_dir / f"prepared-{token}"
            try:
                with self._exclusive_lock():
                    work.mkdir(mode=0o700, parents=True, exist_ok=True)
                    preview = self._prepare_restore_preview(
                        archive_path,
                        key,
                        work_dir=work,
                        token=token,
                        source_upload=source_upload,
                    )
                    self._set_restore_status(
                        id=token,
                        backup_id=preview["id"],
                        release=preview["release"],
                        status="verified",
                        stage="verified",
                        message="Archive verified — ready to restore.",
                        finished_at=time.time(),
                        error="",
                        preview=preview,
                    )
            except Exception as exc:  # noqa: BLE001
                shutil.rmtree(work, ignore_errors=True)
                LOG.warning("Async restore verification failed: %s", exc)
                self._set_restore_status(
                    id=token,
                    status="verify_failed",
                    stage="verify_failed",
                    message=str(exc),
                    error=str(exc),
                    finished_at=time.time(),
                    preview=None,
                )

        thread = threading.Thread(target=_worker, name=f"verify-{token}", daemon=False)
        self._restore_thread = thread
        thread.start()
        return self.restore_status()

    def restore_status(self) -> dict[str, Any]:
        data = _read_json(self.state_dir / RESTORE_STATUS)
        if not data:
            return {"status": "idle"}
        return data

    def _set_restore_status(self, **fields: Any) -> None:
        current = _read_json(self.state_dir / RESTORE_STATUS) or {}
        current.update(fields)
        current["updated_at"] = time.time()
        _write_json(self.state_dir / RESTORE_STATUS, current)

    def start_restore_from_verified(
        self,
        verify_token: str,
        *,
        pause_schedules: bool = True,
        skip_safety_snapshot: bool = False,
    ) -> dict[str, Any]:
        """Apply an already-decrypted, verified snapshot staged by `start_verify_async` (zero re-decrypt!)."""
        if not BACKUP_ID.fullmatch(verify_token):
            raise restore.Rejected("Invalid verification token")
        work = self.snapshots_dir / f"prepared-{verify_token}"
        meta = _read_json(work / "prepared.json")
        if not meta or meta.get("token") != verify_token:
            raise restore.Rejected("Verified restore session expired. Please verify the backup again.")
        snap_root = Path(meta["snap_root"])
        manifest = meta["manifest"]
        source_upload = meta.get("source_upload")
        temp_archive = (
            (self.archives_dir / source_upload) if isinstance(source_upload, str) and source_upload else None
        )

        with self._exclusive_lock():
            if (self.state_dir / JOURNAL).exists():
                raise restore.Rejected("Another backup or restore needs recovery first")
            top, rows = self._topology()
            self._assert_no_foreign_writers(top, rows)
            if not snap_root.is_dir():
                raise restore.Rejected("Verified snapshot data is no longer staged. Please verify again.")
            self._preflight_restore(
                snap_root, manifest, top, require_safety_headroom=not skip_safety_snapshot
            )
            restore_id = hashlib.sha256(f"{manifest['id']}-{time.time_ns()}".encode()).hexdigest()[:32]
            self._set_restore_status(
                id=restore_id,
                backup_id=manifest["id"],
                release=manifest["release"],
                status="applying",
                stage="stopping",
                message="Stopping services and preparing restore…",
                started_at=time.time(),
                finished_at=None,
                error="",
                pause_schedules=pause_schedules,
            )

        thread = threading.Thread(
            target=self._run_restore_worker,
            args=(
                restore_id,
                snap_root,
                manifest,
                work,
                pause_schedules,
                temp_archive,
                skip_safety_snapshot,
            ),
            name=f"restore-{restore_id}",
            daemon=False,
        )
        self._restore_thread = thread
        thread.start()
        return {
            "id": restore_id,
            "backup_id": manifest["id"],
            "release": manifest["release"],
            "bytes": manifest["bytes"],
            "status": "applying",
        }

    def start_restore(
        self,
        archive_path: Path,
        secret_key: str,
        *,
        pause_schedules: bool = True,
        cleanup_archive: bool = False,
        skip_safety_snapshot: bool = False,
    ) -> dict[str, Any]:
        """Direct decrypt + verify + apply path (kept for API backwards compatibility / CLI rehearsal)."""
        if not archive_path.is_file():
            raise restore.Rejected("Backup archive file not found")
        work = Path(tempfile.mkdtemp(prefix="restore-", dir=self.snapshots_dir))
        try:
            with self._exclusive_lock():
                if (self.state_dir / JOURNAL).exists():
                    raise restore.Rejected("Another backup or restore needs recovery first")
                top, rows = self._topology()
                self._assert_no_foreign_writers(top, rows)
                snap_root, manifest = self._decrypt_and_verify(archive_path, secret_key, work_dir=work)
                self._preflight_restore(
                    snap_root, manifest, top, require_safety_headroom=not skip_safety_snapshot
                )
                restore_id = hashlib.sha256(f"{manifest['id']}-{time.time_ns()}".encode()).hexdigest()[:32]
                self._set_restore_status(
                    id=restore_id,
                    backup_id=manifest["id"],
                    release=manifest["release"],
                    status="applying",
                    stage="stopping",
                    message="Archive verified. Stopping services and preparing restore…",
                    started_at=time.time(),
                    finished_at=None,
                    error="",
                    pause_schedules=pause_schedules,
                )
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            if cleanup_archive:
                archive_path.unlink(missing_ok=True)
            raise

        thread = threading.Thread(
            target=self._run_restore_worker,
            args=(
                restore_id,
                snap_root,
                manifest,
                work,
                pause_schedules,
                archive_path if cleanup_archive else None,
                skip_safety_snapshot,
            ),
            name=f"restore-{restore_id}",
            daemon=False,
        )
        self._restore_thread = thread
        thread.start()
        return {
            "id": restore_id,
            "backup_id": manifest["id"],
            "release": manifest["release"],
            "bytes": manifest["bytes"],
            "status": "applying",
        }

    def _ensure_dynamic_volumes(self, top: StackTopology, manifest: dict[str, Any]) -> dict[str, str]:
        """Ensure any dynamic broker volumes referenced by the backup exist with exact labels."""
        existing = set(_docker("volume", "ls", "-q").splitlines())
        target_map: dict[str, str] = dict(top.core_volumes)
        for vname, labels in manifest.get("dynamic", {}).items():
            if vname not in existing:
                label_args: list[str] = []
                for k, v in sorted(labels.items()):
                    label_args.extend(["--label", f"{k}={v}"])
                _docker("volume", "create", "--driver", "local", *label_args, "--", vname)
            target_map[vname] = vname
        return target_map

    def _run_restore_worker(
        self,
        restore_id: str,
        snap_root: Path,
        manifest: dict[str, Any],
        work_dir: Path,
        pause_schedules: bool,
        temp_archive: Path | None,
        skip_safety_snapshot: bool = False,
    ) -> None:
        # Small grace window so the HTTP 202 response flushes to the user's browser before backend stops.
        time.sleep(1.0)
        safety_id = hashlib.sha256(f"safety-{restore_id}".encode()).hexdigest()[:32]
        safety_dir = self.snapshots_dir / safety_id
        has_safety = False
        recorded: list[dict[str, Any]] = []
        rolled_back = False
        try:
            with self._exclusive_lock():
                top, rows = self._topology()
                self._assert_no_foreign_writers(top, rows)

                self._set_restore_status(stage="stopping", message="Stopping services cleanly…")
                # Stop backend FIRST so no new chats/requests/DB writes can happen while
                # downstream dependencies (broker, gateway, temporal, postgres) shut down.
                restore_stop_order = ("backend", *STOP_FOR_CAPTURE)
                recorded = self._stop_services(top, restore_stop_order)

                # 1. Capture automatic pre-restore safety snapshot unless explicitly skipped for tight disk.
                if not skip_safety_snapshot:
                    self._set_restore_status(
                        stage="safety_snapshot",
                        message="Creating pre-restore safety snapshot…",
                    )
                    safety_meta = self.snapshots_dir / f".safety-meta-{restore_id}.json"
                    _write_json(
                        safety_meta,
                        {
                            "id": safety_id,
                            "app": top.project,
                            "environment": top.environment,
                            "release": top.release,
                            "created_at": datetime.now(UTC).isoformat(),
                            "core": top.core_volumes,
                            "dynamic": top.dynamic_volumes,
                            "postgres_image": top.postgres_image,
                        },
                    )
                    try:
                        safety_volumes = {**top.core_volumes, **{n: n for n in top.dynamic_volumes}}
                        self._run_helper(
                            "capture",
                            volume_map=safety_volumes,
                            readonly=True,
                            extra_args=[
                                "--target",
                                f"/staging/snapshots/{safety_dir.name}",
                                "--meta",
                                f"/staging/snapshots/{safety_meta.name}",
                            ],
                        )
                        has_safety = True
                    finally:
                        safety_meta.unlink(missing_ok=True)

                # 2. Apply verified backup datasets into target volumes.
                self._set_restore_status(
                    stage="restoring",
                    message="Restoring volumes and verifying checksums…",
                )
                target_map = self._ensure_dynamic_volumes(top, manifest)
                snap_rel = snap_root.relative_to(self.base_dir)
                try:
                    self._run_helper(
                        "apply",
                        volume_map=target_map,
                        readonly=False,
                        extra_args=["--snapshot", f"/staging/{snap_rel}"],
                    )
                except Exception as apply_exc:
                    if has_safety:
                        LOG.exception("Restore apply failed; rolling back to pre-restore safety snapshot")
                        self._set_restore_status(
                            stage="rolling_back",
                            message="Restore copy failed; rolling back to pre-restore safety snapshot…",
                        )
                        safety_volumes = {**top.core_volumes, **{n: n for n in top.dynamic_volumes}}
                        self._run_helper(
                            "apply",
                            volume_map=safety_volumes,
                            readonly=False,
                            extra_args=["--snapshot", f"/staging/snapshots/{safety_dir.name}"],
                        )
                        rolled_back = True
                        raise restore.Rejected(
                            f"Restore failed and was safely rolled back to the previous state: {apply_exc}"
                        ) from apply_exc
                    raise restore.Rejected(
                        f"Restore failed (safety snapshot was skipped): {apply_exc}"
                    ) from apply_exc

                # Optional marker file so backend pauses managed schedules once it starts up.
                pause_marker = self.control_dir / "post-restore-pause-schedules"
                if pause_schedules:
                    pause_marker.write_text(restore_id, encoding="ascii")
                    os.chown(pause_marker, APP_UID, APP_UID)
                else:
                    pause_marker.unlink(missing_ok=True)

                # Reset durable phase to open so backend boots cleanly after restore.
                phase_tmp = self.control_dir / ".phase-restore"
                phase_tmp.write_bytes(b"open")
                os.chown(phase_tmp, APP_UID, APP_UID)
                phase_tmp.replace(self.control_dir / "phase")

                # 3. Restart the entire stack cleanly in dependency order.
                self._set_restore_status(stage="restarting", message="Starting restored Denkzeug services…")
                self._start_services(recorded, START_AFTER_RESTORE, wait_healthy=True)
                recorded = []

                self._set_restore_status(
                    status="completed",
                    stage="done",
                    message="Instance restored and verified.",
                    finished_at=time.time(),
                    error="",
                )
        except Exception as exc:  # noqa: BLE001
            LOG.exception("In-UI restore failed")
            if recorded:
                try:
                    self._start_services(recorded, START_AFTER_RESTORE, wait_healthy=True)
                except Exception:  # noqa: BLE001
                    LOG.exception("Could not restart services after restore failure")
            self._set_restore_status(
                status="failed",
                stage="rolled_back" if rolled_back else "failed",
                message=str(exc),
                error=str(exc),
                finished_at=time.time(),
            )
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
            shutil.rmtree(safety_dir, ignore_errors=True)
            if temp_archive is not None:
                temp_archive.unlink(missing_ok=True)

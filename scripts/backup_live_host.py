"""Root-only lifecycle for a private format-2 capture on a dedicated Docker host.

The trusted backend must already have drained execution and hold its read-only
admission leases for this job. The host does not change application admission or
publish an archive. Run recovery before reopening the application. Do not run
the legacy backup controller concurrently or bypass host locks with manual Docker
or Coolify operations. Host administrators and the local Docker daemon are trusted.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import time
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from scripts import backup_host
from scripts import backup_restore as restore
from scripts import staging_refresh_host as storage
from scripts.backup_seal import Dataset, seal

# The broker can restart workers and mount/create dynamic volumes using Docker.
# Stop it first, then close MCP clients before servers and PostgreSQL last.
STOP = ("docker-broker", "worker", "agentgateway", "workflow-mcp", "temporal", "maxio", "postgres")
START = ("postgres", "temporal", "maxio", "workflow-mcp", "agentgateway", "worker", "docker-broker")
SERVICES = frozenset((*STOP, "backend"))
CONTROL = "BACKUP_CONTROL_DIR"
JOURNAL = "live-capture.json"
MARKER = "offline.json"
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
NO_RESTART = "no"
JsonObject = dict[str, Any]
VolumeIdentity = tuple[str, str, int, int, int, dict[str, str]]


class DatasetSize(TypedDict):
    name: str
    bytes: int
    entries: int


@dataclass
class Topology:
    engine: Path
    members: dict[str, JsonObject]
    core: dict[str, Dataset]
    dynamic: dict[str, Dataset]
    paths: dict[str, Path]
    volumes: dict[str, VolumeIdentity]
    release: str
    control: Path
    protected_networks: set[str]


def _docker(*args: str, timeout: int = 120) -> str:
    # Never honor a remote Docker context or forward inspect output (secrets).
    return restore.command("/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args, timeout=timeout)


def _rows() -> list[JsonObject]:
    for _ in range(3):
        ids = _docker("ps", "-aq", "--no-trunc").split()
        rows = json.loads(_docker("inspect", *ids)) if ids else []
        if set(ids) == {r["Id"] for r in rows} == set(_docker("ps", "-aq", "--no-trunc").split()):
            return rows
    raise restore.Rejected("Docker container inventory did not stabilize")


def _inspect(cid: str) -> JsonObject:
    restore.require(restore.matches(CONTAINER_ID, cid), "Invalid container ID")
    rows = json.loads(_docker("inspect", cid))
    restore.require(len(rows) == 1 and rows[0]["Id"] == cid, "Docker container identity changed")
    return rows[0]


def _restart(row: JsonObject) -> str:
    policy = row["HostConfig"]["RestartPolicy"]
    name: object = policy["Name"]
    retries: object = policy["MaximumRetryCount"]
    restore.require(
        isinstance(name, str)
        and name in {"", "no", "always", "unless-stopped", "on-failure"}
        and type(retries) is int
        and retries >= 0
        and (not retries or name == "on-failure"),
        "Unsupported container restart policy",
    )
    if retries:
        return f"on-failure:{retries}"
    return name if isinstance(name, str) and name else NO_RESTART


def _running(row: JsonObject) -> bool:
    state = row["State"]
    status: object = state["Status"]
    return status == "running" and state["Running"] is True and state["Paused"] is False


def _ready(row: JsonObject) -> bool:
    status: object = row["State"].get("Health", {}).get("Status", "healthy")
    return _running(row) and status == "healthy"


def _mount(row: JsonObject, target: str) -> JsonObject:
    matches = [m for m in row["Mounts"] if m["Destination"] == target]
    restore.require(len(matches) == 1, "Expected a unique service mount")
    return matches[0]


def _identity(row: JsonObject) -> dict[str, str]:
    return {"id": row["Id"], "service": storage.service(row), "image": row["Image"], "name": row["Name"]}


def _boot() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def _stamp(path: Path) -> tuple[int, ...]:
    item = path.lstat()
    return item.st_dev, item.st_ino, item.st_mode, item.st_size, item.st_mtime_ns, item.st_ctime_ns


def _dataset_signatures(topology: Topology) -> dict[str, tuple[str, dict[str, tuple[int, ...]]]]:
    """Watch for source changes even if a short-lived writer leaves no container behind.

    ctime detects writes restored to the old size/mtime. Backend root directory
    metadata and SQLite SHM are excluded: read-only SQLite connections can create
    SHM or update its locking state. SQLite's root-owned backup reader may
    call fchown on an existing WAL, advancing ctime without writing to it.
    Compare the WAL's exact bytes and ownership instead.
    """
    result = {}
    for name, dataset in sorted((topology.core | topology.dynamic).items()):
        base = dataset["mountpoint"]
        pending = [base]
        signature = hashlib.sha256()
        sqlite_meta: dict[str, tuple[int, ...]] = {}
        while pending:
            path = pending.pop()
            if name == "backend-data" and path == base / "nautionette.db-shm":
                continue
            stamp = _stamp(path)
            if name == "backend-data" and path == base:
                stamp = stamp[:3]
            relative = str(path.relative_to(base))
            if name == "backend-data" and relative == "nautionette.db-wal":
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    restore.require(
                        stat.S_ISREG(info.st_mode)
                        and info.st_nlink == 1
                        and (info.st_dev, info.st_ino) == stamp[:2],
                        "Backend SQLite WAL identity is invalid",
                    )
                    stamp = (*stamp[:-1], info.st_uid, info.st_gid)
                    signature.update(hashlib.file_digest(stream, "sha256").digest())
            if name == "backend-data" and relative in {
                ".",
                "nautionette.db",
                "nautionette.db-wal",
                "nautionette.db-journal",
            }:
                sqlite_meta[relative] = stamp
            signature.update(repr((relative, stamp)).encode("utf-8", "surrogateescape"))
            if stat.S_ISDIR(stamp[2]):
                pending.extend(sorted(path.iterdir(), reverse=True))
        result[name] = (signature.hexdigest(), sqlite_meta)
    return result


class HostCapture:
    def __init__(self, state: Path, project: str, environment: str, *, control: Path) -> None:
        restore.require(
            restore.matches(restore.PROJECT, project) and restore.matches(restore.RELEASE, environment),
            "Invalid capture environment or project",
        )
        self.state = state  # Provision a root-only directory; never supplied by the app.
        self.control = control
        self.project = project
        self.environment = environment

    @property
    def _guard(self) -> Path:
        return storage.ROOT / "backups" / self.project

    @contextmanager
    def _lock(self):
        restore.require(os.geteuid() == 0, "Live capture must run as root on the Docker host")
        restore.private(self.state)
        with backup_host.maintenance_lock(blocking=False):
            restore.LOCK.mkdir(mode=0o700, exist_ok=True)
            restore.private(restore.LOCK)
            with (restore.LOCK / "restore.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                yield

    def _available(self) -> None:
        restore.require(
            not os.path.lexists(self.state / JOURNAL) and not os.path.lexists(self._guard / MARKER),
            "An unfinished host backup or restore needs recovery",
        )
        backup_host.idle_maintenance(self.project)

    def _topology(self) -> tuple[Topology, list[JsonObject]]:
        info = json.loads(_docker("info", "--format", "{{json .}}"))
        restore.require(
            info["OSType"] == "linux"
            and not info.get("LiveRestoreEnabled")
            and not any("rootless" in s or "userns" in s for s in (info.get("SecurityOptions") or [])),
            "Only local rootful Linux Docker without live-restore or user namespace remapping is supported",
        )
        engine = restore.directory(Path(info["DockerRootDir"]))
        rows = _rows()
        groups = defaultdict(list)
        for row in rows:
            labels = storage.labels(row)
            if labels.get(restore.PROJECT_LABEL) == self.project and storage.service(row) in SERVICES:
                if labels.get("com.docker.compose.oneoff", "false").lower() != "true":
                    groups[storage.service(row)].append(row)
        restore.require(
            set(groups) == SERVICES and all(len(rs) == 1 or svc == "worker" for svc, rs in groups.items()),
            "Expected one complete Compose stack with one or more workers",
        )
        members = {r["Id"]: r for rs in groups.values() for r in rs}
        restore.require(
            all(
                restore.matches(CONTAINER_ID, cid) and restore.matches(IMAGE_ID, r["Image"])
                for cid, r in members.items()
            ),
            "Invalid Docker image or container identity",
        )
        backend = groups["backend"][0]
        settings = storage.env(backend)
        release = settings.get("APP_RELEASE_TAG") or settings.get("APP_VERSION")
        if (
            settings.get("APP_ENVIRONMENT") != self.environment
            or not isinstance(release, str)
            or not restore.matches(restore.RELEASE, release)
        ):
            raise restore.Rejected("Unexpected backend environment or release")
        mounts = {key: _mount(groups[svc][0], dest) for key, (svc, dest) in storage.DATASETS.items()}
        restore.require(
            all(m["Type"] == "volume" and m["RW"] is True for m in mounts.values()),
            "Core data must use writable named volumes",
        )
        names = {key: m["Name"] for key, m in mounts.items()}
        namespace = names["workflows"]
        restore.require(
            len(set(names.values())) == len(restore.CORE)
            and all(restore.matches(restore.VOLUME, n) for n in names.values())
            and storage.env(groups["docker-broker"][0]).get("WORKFLOWS_VOLUME") == namespace,
            "Unexpected core or broker volume mapping",
        )
        capacity = _mount(backend, "/output-storage")
        restore.require(
            capacity["Type"] == "volume"
            and capacity["Name"] == names["maxio-data"]
            and capacity["RW"] is False,
            "Backend must mount only read-only MaxIO capacity data",
        )
        control_target = settings.get(CONTROL, "")
        target = Path(control_target)
        restore.require(
            target.is_absolute() and str(target) == control_target and ".." not in target.parts,
            "Backend backup admission is not configured on an absolute mounted directory",
        )
        control_mount = _mount(backend, control_target)
        control = restore.directory(self.control)
        restore.require(
            control_mount["Type"] == "bind"
            and control_mount["RW"] is True
            and control_mount["Source"] == str(control)
            and not restore.beneath(control, engine),
            "Expected the provisioned private admission bind mount",
        )
        registered = set(_docker("volume", "ls", "-q").splitlines())
        labeled = set(
            _docker("volume", "ls", "-q", "--filter", f"label={restore.DEPLOYMENT}={namespace}").splitlines()
        )
        prefixes = _dynamic_prefixes(namespace)
        dynamic_names = labeled | {n for n in registered if n.startswith(prefixes)}
        expected = set(names.values()) | dynamic_names
        restore.require(
            len(expected) == len(names) + len(dynamic_names)
            and expected <= registered
            and all(restore.matches(restore.VOLUME, n) for n in expected),
            "Ambiguous Docker volume inventory",
        )
        volumes = {v["Name"]: v for v in json.loads(_docker("volume", "inspect", *sorted(expected)))}
        restore.require(set(volumes) == expected, "Docker volume inventory changed")
        paths, identities = {}, {}
        mountpoints = restore.mounts()
        restore.no_nested_mounts(control, mountpoints, allow_root=False)
        core, dynamic = {}, {}
        by_volume = {v: k for k, v in names.items()}
        for name, volume in volumes.items():
            path = engine / "volumes" / name / "_data"
            labels = volume.get("Labels") or {}
            restore.require(
                volume["Driver"] == volume["Scope"] == "local"
                and not volume.get("Options")
                and volume["Mountpoint"] == str(restore.directory(path))
                and volume.get("CreatedAt"),
                "Only ordinary local Docker volumes are supported",
            )
            restore.no_nested_mounts(path.parent, mountpoints, allow_root=False)
            paths[name] = path
            dev, ino, mode, *_ = _stamp(path)
            identities[name] = (volume["CreatedAt"], str(path), dev, ino, mode, labels)
            dataset: Dataset = {"name": name, "mountpoint": path, "labels": labels}
            if name in dynamic_names:
                restore.require(
                    restore.dynamic_labels(name, labels, namespace) and name not in restore.CORE,
                    "Unexpected or mislabeled broker volume",
                )
                dynamic[name] = dataset
            else:
                key = by_volume[name]
                restore.require(
                    labels.get(restore.PROJECT_LABEL) == self.project
                    and labels.get(restore.VOLUME_LABEL) == key
                    and restore.DEPLOYMENT not in labels,
                    "Unexpected Compose volume labels",
                )
                restore.require(mounts[key]["Source"] == str(path), "Service volume mountpoint changed")
                core[key] = dataset
        restore.require(
            capacity["Source"] == str(paths[names["maxio-data"]]), "Unexpected backend capacity mountpoint"
        )
        protected = set(groups["postgres"][0]["NetworkSettings"]["Networks"])
        restore.require(bool(protected), "PostgreSQL must be on a dedicated Docker network")
        return Topology(engine, members, core, dynamic, paths, identities, release, control, protected), rows

    def _foreign(self, top: Topology, rows: list[JsonObject]) -> None:
        backend = next(cid for cid, r in top.members.items() if storage.service(r) == "backend")
        backend_paths = {
            top.core[key]["mountpoint"] for key, (svc, _) in storage.DATASETS.items() if svc == "backend"
        }
        for row in rows:
            cid = row["Id"]
            labels = storage.labels(row)
            owned = cid in top.members
            if not owned and row["State"]["Status"] == "exited" and _restart(row) == NO_RESTART:
                continue
            if not owned:
                networks = row["NetworkSettings"]["Networks"]
                network_mode = row["HostConfig"].get("NetworkMode", "")
                restore.require(
                    labels.get(restore.DEPLOYMENT) != top.core["workflows"]["name"]
                    and network_mode != "host"
                    and not network_mode.startswith("container:")
                    and not set(networks).intersection(top.protected_networks)
                    and not (
                        labels.get(restore.PROJECT_LABEL) == self.project
                        and storage.service(row) == "temporal-schema"
                    ),
                    "An agent, installer or foreign database client is still active",
                )
            for mount in row["Mounts"]:
                src = mount.get("Source")
                source = Path(src).resolve() if src else None
                named = mount.get("Name") in top.paths
                overlap = [
                    p
                    for p in (*top.paths.values(), top.control)
                    if source and (restore.beneath(source, p) or restore.beneath(p, source))
                ]
                if not named and not overlap:
                    continue
                restore.require(owned, "A foreign container references a protected volume or bind path")
                if cid == backend:
                    restore.require(
                        (named or (source == top.control and mount["Type"] == "bind"))
                        and source in overlap
                        and len(overlap) == 1
                        and (source in backend_paths or source == top.control or mount["RW"] is False),
                        "Backend has an unexpected writable protected mount",
                    )
                else:
                    restore.require(
                        top.control not in overlap and mount.get("Name") not in top.dynamic,
                        "A service has access to admission state or dynamic data",
                    )

    def _admission(self, top: Topology, job_id: str, *, leases: bool) -> None:
        def read(name: str) -> bytes:
            fd = os.open(top.control / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                restore.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Invalid admission file")
                return stream.read(65537)

        restore.require(read("phase") == b"read-only", "Backend has not entered read-only admission")
        job = json.loads(read("job.json"))
        restore.require(
            job["id"] == job_id and (not leases or job["status"] == "capturing"),
            "Backend admission belongs to another job or phase",
        )
        if leases:
            for name in ("coordinator.lock", "work.lock", "mutation.lock"):
                fd = os.open(top.control / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
                try:
                    info = os.fstat(fd)
                    restore.require(
                        stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Invalid admission lease"
                    )
                    try:
                        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    raise restore.Rejected("Backend has not acquired all exclusive admission leases")
                finally:
                    os.close(fd)

    def inventory(self) -> list[DatasetSize]:
        with self._lock():
            self._available()
            top, rows = self._topology()
            self._foreign(top, rows)
            restore.require(all(_running(row) for row in top.members.values()), "Stack is not online")
            result: list[DatasetSize] = []
            for name, item in sorted((top.core | top.dynamic).items()):
                # du counts hard links once and stats symlinks without traversing them.
                path = str(item["mountpoint"])
                size = int(restore.command("/usr/bin/du", "-sbx", "--", path, timeout=600).split()[0])
                entries = len(restore.command("/usr/bin/find", path, "-xdev", "-printf", ".", timeout=600))
                result.append({"name": name, "bytes": size, "entries": entries})
            return result

    datasets = inventory

    def _save(self, tx: JsonObject) -> None:
        backup_host.write(self.state, JOURNAL, tx)

    def _marker(self, job_id: str) -> dict[str, str]:
        return {"phase": "live-capture", "project": self.project, "job": job_id, "state": str(self.state)}

    def _check(self, tx: JsonObject, *, frozen: bool = False) -> Topology:
        restore.require(
            self._check_marker(tx), "Host maintenance guard is missing; recovery requires inspection"
        )
        top, rows = self._topology()
        restore.require(
            tx["identity"] == self._record(top),
            "Exact service, release, or volume identity changed",
        )
        self._foreign(top, rows)
        backend = next(r for r in top.members.values() if storage.service(r) == "backend")
        restore.require(_running(backend), "Backend is no longer online")
        if frozen:
            restore.require(
                backend["State"]["StartedAt"] == tx["backend_start"], "Backend restarted during capture"
            )
            for item in tx["services"]:
                row = top.members[item["id"]]
                restore.require(
                    _restart(row) == NO_RESTART
                    and row["State"]["FinishedAt"] == item.get("finished")
                    and self._clean(row, item["service"]),
                    "A captured service is no longer cleanly stopped",
                )
        return top

    @staticmethod
    def _record(top: Topology) -> JsonObject:
        # JSON-native representation for exact comparisons after controller restart.
        return {
            "release": top.release,
            "engine": str(top.engine),
            "control": str(top.control),
            "volumes": {k: list(v) for k, v in top.volumes.items()},
            "networks": sorted(top.protected_networks),
            "core": {key: item["name"] for key, item in top.core.items()},
            "members": sorted((_identity(r) for r in top.members.values()), key=lambda r: r["id"]),
        }

    @staticmethod
    def _clean(row: JsonObject, svc: str) -> bool:
        state = row["State"]
        # Uvicorn re-raises its captured SIGTERM after graceful application shutdown.
        allowed = {0, 143} if svc == "workflow-mcp" else {0}
        status: object = state["Status"]
        return (
            status == "exited"
            and state["Running"] is False
            and state["OOMKilled"] is False
            and not state.get("Error")
            and state["ExitCode"] in allowed
        )

    def _exact(self, item: JsonObject) -> JsonObject:
        row = _inspect(item["id"])
        restore.require(
            _identity(row) == {key: item[key] for key in ("id", "service", "image", "name")}
            and storage.labels(row).get(restore.PROJECT_LABEL) == self.project,
            "Journaled container identity changed",
        )
        return row

    def _shutdown(self, tx: JsonObject) -> None:
        for item in tx["services"]:
            top = self._check(tx)
            self._admission(top, tx["job"], leases=True)
            row = self._exact(item)
            restore.require(
                _running(row)
                and row["State"]["StartedAt"] == item["started"]
                and _restart(row) == item["restart"],
                "Service changed before shutdown",
            )
            item["step"] = "disabling"
            self._save(tx)
            cid, svc = item["id"], item["service"]
            _docker("update", "--restart=no", cid)
            item["step"] = "stopping"
            self._save(tx)
            signal = ["--signal", "SIGINT"] if svc == "maxio" else []
            # Bound our wait, not Docker's grace period: Docker must not escalate
            # to SIGKILL just to produce a backup. A lost reply keeps the journal.
            _docker("stop", *signal, "--time", "-1", cid, timeout=item["grace"])
            row = self._exact(item)
            restore.require(
                not row["State"]["Running"] and row["State"]["Status"] == "exited",
                "Service shutdown outcome is uncertain",
            )
            item["finished"] = row["State"]["FinishedAt"]
            item["step"] = "stopped"
            self._save(tx)
            restore.require(self._clean(row, svc), "A service did not shut down cleanly")

    def capture(self, job_id: str, root: Path) -> None:
        restore.require(
            restore.matches(restore.ID, job_id) and root.name == job_id, "Invalid snapshot job ID"
        )
        with self._lock():
            self._available()
            restore.private(root.parent)
            restore.require(not os.path.lexists(root), "Snapshot root already exists")
            top, rows = self._topology()
            self._foreign(top, rows)
            restore.require(
                not restore.beneath(root, top.engine)
                and not restore.beneath(self.state, top.engine)
                and not restore.beneath(root, self.state),
                "Snapshot or journal overlaps protected storage",
            )
            restore.require(
                all(_ready(row) for row in top.members.values()), "Stack is not healthy before capture"
            )
            self._admission(top, job_id, leases=True)
            services: list[JsonObject] = []
            for svc in STOP:
                for row in sorted(top.members.values(), key=lambda row: row["Id"]):
                    if storage.service(row) != svc:
                        continue
                    grace = row["Config"].get("StopTimeout") or 90
                    restore.require(type(grace) is int and 0 < grace <= 3600, "Unsupported shutdown timeout")
                    services.append(
                        {
                            **_identity(row),
                            "restart": _restart(row),
                            "grace": max(90, grace),
                            "started": row["State"]["StartedAt"],
                            "step": "pending",
                        }
                    )
            tx = {
                "version": 1,
                "project": self.project,
                "environment": self.environment,
                "job": job_id,
                "root": str(root),
                "parent": list(_stamp(root.parent)[:2]),
                "boot": _boot(),
                "phase": "shutdown",
                "backend_start": next(
                    r["State"]["StartedAt"] for r in top.members.values() if storage.service(r) == "backend"
                ),
                "services": services,
                "identity": self._record(top),
            }
            self._guard.mkdir(mode=0o700, parents=True, exist_ok=True)
            restore.private(self._guard)
            backup_host.sync_directory(self._guard.parent)
            backup_host.sync_directory(storage.ROOT)
            # Persist the recovery plan and shared deployment guard before the first mutation.
            self._save(tx)
            backup_host.write(self._guard, MARKER, self._marker(job_id))
            try:
                self._shutdown(tx)
                since = time.time_ns()
                frozen = self._check(tx, frozen=True)
                self._admission(frozen, job_id, leases=True)
                signature = _dataset_signatures(frozen)

                def verify_fence() -> None:
                    observed = self._check(tx, frozen=True)
                    self._admission(observed, job_id, leases=True)
                    changed = _dataset_signatures(observed)
                    if changed != signature:
                        logical = sorted(
                            name for name in restore.CORE if changed.get(name) != signature.get(name)
                        )
                        if "backend-data" in logical:
                            before, after = signature["backend-data"][1], changed["backend-data"][1]
                            files = sorted(
                                name
                                for name in before.keys() | after.keys()
                                if before.get(name) != after.get(name)
                            )
                            logical.append("SQLite metadata " + (", ".join(files) if files else "unchanged"))
                        if any(changed.get(name) != signature.get(name) for name in observed.dynamic):
                            logical.append("broker-managed data")
                        raise restore.Rejected(
                            "A source dataset changed during capture: " + ", ".join(logical)
                        )
                    _events(observed, since, postgres_image)

                postgres_image = next(i["image"] for i in services if i["service"] == "postgres")
                tx["phase"] = "sealing"
                self._save(tx)
                try:
                    seal(
                        root,
                        project=self.project,
                        environment=self.environment,
                        release=top.release,
                        core=top.core,
                        dynamic=top.dynamic,
                        postgres_image=postgres_image,
                        verify_fence=verify_fence,
                    )
                    verify_fence()  # The sealer also checks around the copy; include manifest verification.
                except BaseException:
                    tx["phase"] = "discard"
                    self._save(tx)
                    raise
                tx["phase"] = "sealed"
                self._save(tx)
            finally:
                self._release(tx, keep=tx["phase"] == "sealed")

    def _discard(self, tx: JsonObject) -> None:
        root = Path(tx["root"])
        restore.private(root.parent)
        restore.require(
            root.name == tx["job"] and list(_stamp(root.parent)[:2]) == tx["parent"],
            "Snapshot directory identity changed during recovery",
        )
        if os.path.lexists(root):
            restore.private(root)
            restore.no_nested_mounts(root, restore.mounts(), allow_root=False)
            shutil.rmtree(root)
            backup_host.sync_directory(root.parent)

    def _release(self, tx: JsonObject, *, keep: bool = False) -> None:
        guard_exists = self._check_marker(tx)
        if tx["phase"] == "resumed" or all(item["step"] == "pending" for item in tx["services"]):
            if tx["phase"] == "resumed" and not keep:
                self._discard(tx)
            self._clear(tx)
            return
        restore.require(guard_exists, "Host maintenance guard is missing; recovery requires inspection")
        # A SIGKILL during seal can leave rsync running after our flock is released.
        # Refuse same-boot automatic recovery without proof those children are gone.
        restore.require(
            tx["phase"] != "sealing" or tx["boot"] != _boot(),
            "Capture interrupted during copy; reboot the disposable host before recovery",
        )
        try:
            if not keep:
                self._discard(tx)
            top = self._check(tx)
            self._admission(top, tx["job"], leases=False)
            same_boot = tx["boot"] == _boot()
            for svc in START:
                self._check(tx)
                for item in tx["services"]:
                    if item["service"] != svc:
                        continue
                    row = self._exact(item)
                    cid, step = item["id"], item["step"]
                    restore.require(
                        _restart(row) in {NO_RESTART, item["restart"]}, "Unexpected restart policy"
                    )
                    if step in {"disabling", "stopping"} and same_boot:
                        # Docker can still be handling a timed-out update/stop. A
                        # changed, exited state is evidence the stop has completed.
                        restore.require(
                            step == "stopping"
                            and row["State"]["Status"] == "exited"
                            and row["State"]["StartedAt"] == item["started"],
                            "Interrupted Docker shutdown is not settled; recovery requires host reboot",
                        )
                    if step == "pending":
                        restore.require(
                            _restart(row) == item["restart"] and (not same_boot or _running(row)),
                            "An untouched service changed during capture",
                        )
                    if not _running(row):
                        restore.require(row["State"]["Status"] == "exited", "Service is not safe to restart")
                        item["step"] = "starting"
                        self._save(tx)
                        _docker("start", cid)
                    if _restart(self._exact(item)) != item["restart"]:
                        _docker("update", "--restart=" + item["restart"], cid)
                    deadline = time.monotonic() + 420
                    while not _ready(self._exact(item)):
                        restore.require(time.monotonic() < deadline, "A service did not recover its health")
                        time.sleep(2)
            top = self._check(tx)
            restore.require(
                all(_ready(r) for r in top.members.values())
                and all(_restart(top.members[item["id"]]) == item["restart"] for item in tx["services"]),
                "Stack did not return to health with its original restart policies",
            )
            self._admission(top, tx["job"], leases=keep)
            tx["phase"] = "resumed"
            self._save(tx)
            self._clear(tx)
        except BaseException:
            if keep:
                self._discard(tx)
            raise

    def _check_marker(self, tx: JsonObject) -> bool:
        if not os.path.lexists(self._guard / MARKER):
            return False
        restore.private(self._guard)
        restore.require(
            backup_host.read(self._guard, MARKER) == self._marker(tx["job"]),
            "Maintenance guard belongs to another operation",
        )
        return True

    def _clear(self, tx: JsonObject) -> None:
        self._check_marker(tx)
        marker = self._guard / MARKER
        if marker.exists():
            marker.unlink()
            backup_host.sync_directory(self._guard)
        (self.state / JOURNAL).unlink()
        backup_host.sync_directory(self.state)

    def release(self, job_id: str) -> None:
        restore.require(restore.matches(restore.ID, job_id), "Invalid snapshot job ID")
        with self._lock():
            if not os.path.lexists(self.state / JOURNAL):
                restore.require(
                    not os.path.lexists(self._guard / MARKER), "No journal for the active host guard"
                )
                return
            tx = backup_host.read(self.state, JOURNAL)
            restore.require(
                (tx["version"], tx["project"], tx["environment"], tx["job"])
                == (1, self.project, self.environment, job_id),
                "Host journal belongs to another job",
            )
            # An interrupted request is never success, even if its point looks complete.
            self._release(tx)


def _dynamic_prefixes(namespace: str) -> tuple[str, ...]:
    digest = hashlib.sha256(namespace.encode()).hexdigest()[:12]
    return tuple(f"{prefix}{digest}-" for prefix in restore.DYNAMIC_PREFIXES)


def _backend_probe(row: JsonObject, action: str) -> bool:
    # Docker logs its own health checks as exec events. Tolerate only the
    # configured backend health command; unrelated execs may bypass admission.
    if action == "exec_die":
        return True  # This cannot start a new writer; the probe may predate the window.
    if action.startswith(("exec_create: ", "exec_start: ")):
        test = (row["Config"].get("Healthcheck") or {}).get("Test", [])
        if test and test[0] == "CMD-SHELL":
            test = ["CMD", *(row["Config"].get("Shell") or ["/bin/sh", "-c"]), *test[1:]]
        return bool(test and test[0] == "CMD" and action.split(": ", 1)[1] == " ".join(test[1:]))
    return False


def _events(top: Topology, since: int, postgres_image: str) -> None:
    # Docker retains at most 256 events. Query unfiltered, rejecting saturation
    # rather than mistake a truncated result for a quiet capture interval.
    def seconds(ns: int) -> str:
        whole, fractional = divmod(ns, 10**9)
        return f"{whole}.{fractional:09d}"

    until = time.time_ns()
    restore.require(until >= since, "Host clock moved backwards during capture")
    events = _docker(
        "events", "--since", seconds(since), "--until", seconds(until), "--format", "{{json .}}"
    ).splitlines()
    restore.require(len(events) < 256, "Docker event history overflowed during capture")
    prefixes = _dynamic_prefixes(top.core["workflows"]["name"])
    helper_events: dict[str, list[str]] = defaultdict(list)
    for line in events:
        event = json.loads(line)
        actor = event["Actor"]["ID"]
        attrs = event["Actor"]["Attributes"]
        kind, action = event["Type"], event["Action"]
        # The sealer runs one isolated pg_controldata helper from the exact image ID.
        # Other container starts/unpauses might be short-lived bind-mount writers;
        # conservatively fail even if they disappeared before we could inspect them.
        if kind == "container" and attrs.get("image") == postgres_image and actor not in top.members:
            if action in {"create", "start"} or (action == "die" and attrs.get("exitCode") == "0"):
                helper_events[actor].append(action)
        unknown_start = (
            kind == "container"
            and action in {"start", "unpause", "restart"}
            and (action != "start" or helper_events.get(actor) != ["create", "start"])
        )
        touched_service = (
            kind == "container"
            and actor in top.members
            and not (
                storage.service(top.members[actor]) == "backend"
                and _backend_probe(top.members[actor], action)
            )
        )
        restore.require(
            not unknown_start
            and not (
                kind == "volume"
                and (
                    actor in top.paths
                    or actor.startswith(prefixes)
                    or attrs.get(restore.DEPLOYMENT) == top.core["workflows"]["name"]
                )
            )
            and not (kind == "network" and attrs.get("name") in top.protected_networks)
            and not touched_service,
            "Docker changed a protected service or volume, or started an unverified container during capture",
        )
    # The sealer runs at most one synchronous --rm helper. A partial or reused
    # lifecycle cannot be identified as that check, even if its image matches.
    restore.require(
        len(helper_events) <= 1
        and all(actions == ["create", "start", "die"] for actions in helper_events.values()),
        "PostgreSQL verification helper lifecycle did not complete in the capture window",
    )

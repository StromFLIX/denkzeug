"""Verify a format-2 recovery point and load it into an empty, offline Docker deployment."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

CORE = frozenset(
    {
        "backend-data",
        "agentgateway-data",
        "postgres-data",
        "workflows",
        "artifacts",
        "projects",
        "chat-sessions",
        "maxio-data",
    }
)
PROJECT_LABEL = "com.docker.compose.project"
VOLUME_LABEL = "com.docker.compose.volume"
DEPLOYMENT = "nautionette.deployment"
DYNAMIC_PREFIXES = ("nautionette-package-", "nautionette-artcraft-")
ID = re.compile(r"[0-9a-f]{32}")
PACKAGE_ID = re.compile(r"(?:(?:pkgr|pkg|art)_)?[0-9a-f]{32}")
SHA256 = re.compile(r"[0-9a-f]{64}")
VOLUME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{1,254}")
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,99}")
RELEASE = re.compile(r"[a-zA-Z0-9.+_-]{1,100}")
MAX_MANIFEST = 4 * 1024 * 1024
RESERVE = 512 * 1024 * 1024
LOCK = Path("/run/denkzeug-offline-restore")


class Rejected(RuntimeError):
    """Safe, actionable operator error."""


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise Rejected(reason)


def matches(pattern: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def directory(path: Path) -> Path:
    require(
        path.is_absolute() and path.resolve(strict=True) == path,
        "Use a real absolute directory without symlinks",
    )
    require(stat.S_ISDIR(path.lstat().st_mode), "Expected a directory")
    return path


def private(path: Path) -> None:
    directory(path)
    info = path.stat()
    require(
        info.st_uid == 0 and not info.st_mode & 0o077,
        "Snapshot/lock directory must be private and root-owned",
    )
    for parent in path.parents:
        info = parent.stat()
        require(
            info.st_uid == 0 and not info.st_mode & 0o022, "Directory ancestors must be controlled by root"
        )


def beneath(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def mounts() -> set[Path]:
    return {
        Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4]))
        for line in Path("/proc/self/mountinfo").read_text(errors="surrogateescape").splitlines()
    }


def no_nested_mounts(root: Path, mountpoints: set[Path], *, allow_root: bool) -> None:
    require(
        all(not beneath(m, root) or (allow_root and m == root) for m in mountpoints),
        "Nested mounts and bind-mounted Docker volume paths are unsupported",
    )


def fingerprint(root: Path) -> dict[str, str | int]:
    """tree-v1: bytes + mode, numeric ownership, xattrs, symlinks and hardlink topology."""
    digest = hashlib.sha256()
    size = 0
    inodes: dict[tuple[int, int], tuple[str, int, int]] = {}
    pending = [directory(root)]
    device = root.stat().st_dev
    while pending:
        path = pending.pop()
        relative = str(path.relative_to(root))
        info = path.lstat()
        require(info.st_dev == device, "Dataset crosses filesystem boundaries")
        value: str | list[str]
        if stat.S_ISDIR(info.st_mode):
            pending.extend(sorted(path.iterdir(), reverse=True))
            value = ""
        elif stat.S_ISLNK(info.st_mode):
            require(info.st_nlink == 1, "Hardlinked symlinks are unsupported")
            value = os.readlink(path)
        elif stat.S_ISREG(info.st_mode):
            inode = info.st_dev, info.st_ino
            if inode in inodes:
                first, expected, seen = inodes[inode]
                value = ["hardlink", first]
                inodes[inode] = first, expected, seen + 1
            else:
                inodes[inode] = relative, info.st_nlink, 1
                size += info.st_size
                with path.open("rb") as stream:
                    value = ["file", hashlib.file_digest(stream, "sha256").hexdigest()]
        else:
            raise Rejected("Dataset contains a special file")
        attrs = {
            name: os.getxattr(path, name, follow_symlinks=False).hex()
            for name in sorted(os.listxattr(path, follow_symlinks=False))
        }
        digest.update(json.dumps([relative, info.st_mode, info.st_uid, info.st_gid, attrs, value]).encode())
        digest.update(b"\n")
    require(
        all(expected == seen for _, expected, seen in inodes.values()), "Hardlink points outside its dataset"
    )
    return {"sha256": digest.hexdigest(), "bytes": size}


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate manifest field")
        result[key] = value
    return result


def dynamic_labels(name: str, labels: Any, namespace: str) -> bool:
    ns = hashlib.sha256(namespace.encode()).hexdigest()[:12]
    if not isinstance(labels, dict) or labels.get(DEPLOYMENT) != namespace:
        return False
    if package := labels.get("nautionette.package"):
        return (
            matches(PACKAGE_ID, package)
            and name == f"nautionette-package-{ns}-{package}"
            and set(labels) == {DEPLOYMENT, "nautionette.package"}
        )
    art = "nautionette.artcraft"
    fields = {field: labels.get(f"{art}.{field}") for field in ("app", "version", "arch", "sha256")}
    return (
        matches(ID, labels.get(art))
        and name == f"nautionette-artcraft-{ns}-{labels[art]}"
        and set(labels) == {DEPLOYMENT, art, f"{art}.app", f"{art}.version", f"{art}.arch", f"{art}.sha256"}
        and all(matches(RELEASE, labels.get(f"{art}.{field}")) for field in ("app", "version", "arch"))
        and fields["arch"] in {"x86_64", "aarch64"}
        and matches(SHA256, fields["sha256"])
        and hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()[:32] == labels[art]
    )


def load_manifest(root: Path) -> dict[str, Any]:
    directory(root)
    no_nested_mounts(root, mounts(), allow_root=True)
    file = root / "manifest.json"
    info = file.lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= MAX_MANIFEST,
        "Invalid manifest file",
    )
    with file.open("rb") as stream:
        manifest = json.loads(stream.read(MAX_MANIFEST + 1), object_pairs_hook=unique_object)
    require(
        isinstance(manifest, dict) and type(manifest.get("format")) is int and manifest["format"] == 2,
        "Only format 2 is supported",
    )
    require(
        matches(ID, root.name) and manifest.get("id") == root.name, "Invalid or partial recovery point ID"
    )
    require(
        set(p.name for p in root.iterdir()) == {"manifest.json", "datasets"}, "Unexpected snapshot layout"
    )
    require(matches(PROJECT, manifest.get("app")), "Invalid Compose project identity")
    require(
        matches(RELEASE, manifest.get("environment")) and matches(RELEASE, manifest.get("release")),
        "Invalid snapshot release/environment",
    )
    timestamp = manifest.get("created_at")
    require(
        isinstance(timestamp, str) and datetime.fromisoformat(timestamp).utcoffset() is not None,
        "Invalid creation timestamp",
    )
    require(manifest.get("fingerprint") == "tree-v1", "Unsupported fingerprint algorithm")
    core, dynamic, datasets = (manifest.get(field) for field in ("core", "dynamic", "datasets"))
    require(
        isinstance(core, dict)
        and set(core) == CORE
        and all(matches(VOLUME, v) for v in core.values())
        and len(set(core.values())) == len(CORE),
        "Invalid core volume mapping",
    )
    require(
        isinstance(dynamic, dict)
        and all(dynamic_labels(n, labels, core["workflows"]) for n, labels in dynamic.items())
        and not set(dynamic).intersection(core.values()),
        "Invalid dynamic volume ownership or identity",
    )
    require(
        isinstance(datasets, dict) and set(datasets) == CORE | set(dynamic), "Incomplete dataset inventory"
    )
    for item in datasets.values():
        require(
            isinstance(item, dict)
            and set(item) == {"sha256", "bytes"}
            and matches(SHA256, item["sha256"])
            and type(item["bytes"]) is int
            and item["bytes"] >= 0,
            "Invalid dataset fingerprint",
        )
    require(
        type(manifest.get("bytes")) is int
        and manifest["bytes"] == sum(d["bytes"] for d in datasets.values()),
        "Manifest total does not match its datasets",
    )
    postgres = manifest.get("postgres")
    require(
        isinstance(postgres, dict)
        and postgres.get("kind") == "physical"
        and matches(re.compile(r"[1-9][0-9]{0,2}"), postgres.get("major"))
        and matches(re.compile(r"sha256:[0-9a-f]{64}"), postgres.get("image_id"))
        and postgres.get("sealed") is True,
        "Unsupported or missing PostgreSQL physical volume identity",
    )
    dataset_root = directory(root / "datasets")
    require(set(p.name for p in dataset_root.iterdir()) == set(datasets), "Unexpected dataset directories")
    return manifest


def verify(root: Path) -> dict[str, Any]:
    manifest = load_manifest(root)
    for name, expected in sorted(manifest["datasets"].items()):
        require(fingerprint(root / "datasets" / name) == expected, f"Dataset checksum mismatch: {name}")
    pg = root / "datasets" / "postgres-data"
    version = pg / "PG_VERSION"
    require(
        version.is_file()
        and not version.is_symlink()
        and version.stat().st_size < 32
        and version.read_text().strip() == manifest["postgres"]["major"],
        "Physical PostgreSQL data does not match its major version",
    )
    require(
        not (pg / "global").is_symlink()
        and (pg / "global" / "pg_control").is_file()
        and not (pg / "global" / "pg_control").is_symlink()
        and not os.path.lexists(pg / "postmaster.pid"),
        "Physical PostgreSQL snapshot is not sealed",
    )
    for name in ("pg_wal", "pg_tblspc"):
        data = directory(pg / name)
        require(
            name != "pg_tblspc" or not any(data.iterdir()), "External PostgreSQL tablespaces are unsupported"
        )
    return manifest


def command(*args: str, timeout: int = 120, strict_stderr: bool = False) -> str:
    try:
        result = subprocess.run(  # noqa: S603
            args,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "DOCKER_CONFIG": str(LOCK / "docker-config")},
        )
    except (OSError, subprocess.SubprocessError):
        raise Rejected(f"{Path(args[0]).name} operation failed; inspect the offline host") from None
    require(
        not strict_stderr or not result.stderr.strip(), "PostgreSQL control file check reported a warning"
    )
    return result.stdout.strip()


def docker(*args: str, strict_stderr: bool = False) -> str:
    return command(
        "/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args, strict_stderr=strict_stderr
    )


def check_postgres_shutdown(root: Path, image_id: str) -> None:
    # Use the exact original image's native tool rather than interpreting the
    # version-dependent binary pg_control structure. Never start the server.
    pg = root / "datasets" / "postgres-data"
    require("," not in str(pg), "PostgreSQL verification path may not contain commas")
    user = pg.stat()
    # Mount at the image's declared VOLUME; otherwise Docker would also
    # allocate an anonymous writable PostgreSQL volume for this read-only check.
    container_pg = "/var/lib/postgresql/data"
    output = docker(
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user",
        f"{user.st_uid}:{user.st_gid}",
        "--env",
        "LC_ALL=C",
        "--entrypoint",
        "pg_controldata",
        "--mount",
        f"type=bind,source={pg},target={container_pg},readonly",
        image_id,
        container_pg,
        strict_stderr=True,
    )
    fields = dict(line.split(":", 1) for line in output.splitlines() if ":" in line)
    require(
        fields.get("Database cluster state", "").strip() == "shut down",
        "PostgreSQL control file does not report a clean primary shutdown",
    )


def inventory_volumes() -> dict[str, Any]:
    names = docker("volume", "ls", "--quiet").splitlines()
    return {v["Name"]: v for v in json.loads(docker("volume", "inspect", *names))} if names else {}


def requested_volumes(manifest: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {
        **{v: {PROJECT_LABEL: manifest["app"], VOLUME_LABEL: key} for key, v in manifest["core"].items()},
        **manifest["dynamic"],
    }


def volume_paths(
    engine: Path, root: Path, expected: dict[str, dict[str, str]], rows: dict[str, Any]
) -> dict[str, Path]:
    paths = {}
    mountpoints = mounts()
    for name, labels in expected.items():
        path = engine / "volumes" / name / "_data"
        require(not beneath(path, root) and not beneath(root, path), "Snapshot overlaps a Docker volume")
        if name in rows:
            row = rows[name]
            require(
                row.get("Driver") == "local"
                and row.get("Scope") == "local"
                and not row.get("Options")
                and row.get("Mountpoint") == str(path),
                f"Not an ordinary local volume: {name}",
            )
            actual = row.get("Labels") or {}
            require(
                actual == labels
                if DEPLOYMENT in labels
                else (
                    DEPLOYMENT not in actual
                    and all(actual.get(key) == value for key, value in labels.items())
                ),
                f"Volume label mismatch: {name}",
            )
            require(not any(directory(path).iterdir()), f"Target volume is not empty: {name}")
        else:
            require(not os.path.lexists(path.parent), f"Unregistered Docker volume directory exists: {name}")
        no_nested_mounts(path.parent, mountpoints, allow_root=False)
        paths[name] = path
    return paths


def assert_offline(manifest: dict[str, Any], paths: dict[str, Path]) -> None:
    ids = docker("ps", "--all", "--quiet", "--no-trunc").splitlines()
    if not ids:
        return
    for row in json.loads(docker("inspect", *ids)):
        labels = row["Config"].get("Labels") or {}
        require(
            labels.get(PROJECT_LABEL) != manifest["app"]
            and labels.get(DEPLOYMENT) != manifest["core"]["workflows"],
            "Target stack or its broker jobs still have containers; remove them before restore",
        )
        for mount in row.get("Mounts", []):
            require(mount.get("Name") not in paths, "A foreign container references a target volume")
            if src := mount.get("Source"):
                source = Path(src).resolve()
                require(
                    not any(beneath(p, source) or beneath(source, p) for p in paths.values()),
                    "A foreign container has a mount overlapping a target volume",
                )


def preflight(
    root: Path, manifest: dict[str, Any], postgres_image: str
) -> tuple[Path, dict[str, Path], dict[str, Any]]:
    info = json.loads(docker("info", "--format", "{{json .}}"))
    require(
        info["OSType"] == "linux"
        and not any("rootless" in s or "userns" in s for s in (info.get("SecurityOptions") or [])),
        "Only rootful Linux Docker without user namespace remapping is supported",
    )
    engine = directory(Path(info["DockerRootDir"]))
    require(not beneath(root, engine), "Keep the snapshot outside Docker's data directory")
    image_id = docker("image", "inspect", "--format", "{{.Id}}", "--", postgres_image)
    require(image_id == manifest["postgres"]["image_id"], "PostgreSQL image ID differs from the source")
    rows = inventory_volumes()
    expected = requested_volumes(manifest)
    for name, row in rows.items():
        labels = row.get("Labels") or {}
        require(
            not (
                name.startswith(DYNAMIC_PREFIXES)
                and labels.get(DEPLOYMENT) == manifest["core"]["workflows"]
                and name not in expected
            ),
            "Unexpected broker volume for this deployment",
        )
    paths = volume_paths(engine, root, expected, rows)
    assert_offline(manifest, paths)
    needed: dict[int, int] = defaultdict(int)
    samples: dict[int, Path] = {}
    for dataset, entry in manifest["datasets"].items():
        path = paths[manifest["core"].get(dataset, dataset)]
        base = path if path.exists() else engine / "volumes"
        dev = base.stat().st_dev
        needed[dev] += entry["bytes"]
        samples[dev] = base
    require(
        all(shutil.disk_usage(samples[d]).free >= n + RESERVE for d, n in needed.items()),
        "Insufficient Docker volume capacity (including 512 MiB reserve)",
    )
    return engine, paths, rows


def restore(
    root: Path, *, project: str, environment: str, release: str, postgres_image: str, confirmed: str
) -> dict[str, Any]:
    require(os.geteuid() == 0, "Restore must be run as root on the Docker host")
    require(confirmed == root.name, "Confirm the exact snapshot ID with --confirm")
    private(root)
    LOCK.mkdir(mode=0o700, exist_ok=True)
    private(LOCK)
    with (LOCK / "restore.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Rejected("Another offline restore is running") from None
        manifest = verify(root)
        require(
            (project, environment, release)
            == (manifest["app"], manifest["environment"], manifest["release"]),
            "Target project, environment or release differs from the snapshot",
        )
        engine, paths, rows = preflight(root, manifest, postgres_image)
        check_postgres_shutdown(root, manifest["postgres"]["image_id"])
        affected = False
        try:
            for name, labels in sorted(requested_volumes(manifest).items()):
                if name in rows:
                    continue
                args = [
                    part for key, value in sorted(labels.items()) for part in ("--label", f"{key}={value}")
                ]
                affected = True
                require(
                    docker("volume", "create", "--driver", "local", *args, "--", name) == name,
                    "Docker did not create the expected volume",
                )
            checked_engine, checked_paths, checked_rows = preflight(root, manifest, postgres_image)
            require(
                engine == checked_engine and paths == checked_paths and paths.keys() <= checked_rows.keys(),
                "Target inventory changed during restore",
            )
            for dataset, expected in sorted(manifest["datasets"].items()):
                target = paths[manifest["core"].get(dataset, dataset)]
                assert_offline(manifest, paths)
                no_nested_mounts(target.parent, mounts(), allow_root=False)
                require(
                    not any(directory(target).iterdir()), f"Target volume is not empty: {target.parent.name}"
                )
                affected = True
                source = root / "datasets" / dataset
                command(
                    "/usr/bin/rsync",
                    "-aHAXS",
                    "--numeric-ids",
                    "--",
                    f"{source}/",
                    f"{target}/",
                    timeout=7200,
                )
                require(
                    fingerprint(target) == expected, f"Restored volume does not match its backup: {dataset}"
                )
            assert_offline(manifest, paths)
            os.sync()
        except (OSError, ValueError, RuntimeError, KeyboardInterrupt):
            if affected:
                print(
                    "Restore incomplete: leave the deployment offline. "
                    "Do not start from partially restored volumes.",
                    file=sys.stderr,
                )
            raise
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("verify").add_argument("snapshot", type=Path)
    apply = actions.add_parser("restore")
    apply.add_argument("snapshot", type=Path)
    for name in ("project", "environment", "release", "postgres-image", "confirm"):
        apply.add_argument(f"--{name}", required=True)
    args = parser.parse_args()
    try:
        if args.action == "verify":
            manifest = verify(args.snapshot)
        else:
            manifest = restore(
                args.snapshot,
                project=args.project,
                environment=args.environment,
                release=args.release,
                postgres_image=args.postgres_image,
                confirmed=args.confirm,
            )
    except (Rejected, OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        message = (
            str(exc) if isinstance(exc, Rejected) else "Invalid snapshot metadata or inaccessible host path"
        )
        print(f"Backup {args.action} failed: {message}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": "verified" if args.action == "verify" else "restored_offline",
                **{field: manifest[field] for field in ("id", "release", "bytes")},
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

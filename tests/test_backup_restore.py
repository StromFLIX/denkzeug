import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from scripts import backup_restore as backup

IMAGE = "sha256:" + "f" * 64


@pytest.fixture
def point(tmp_path):
    path = tmp_path / ("a" * 32)
    path.mkdir()
    core = {key: f"offline-{key}" for key in sorted(backup.CORE)}
    namespace = hashlib.sha256(core["workflows"].encode()).hexdigest()[:12]
    package = "pkgr_" + "c" * 32
    dynamic = {
        f"nautionette-package-{namespace}-{package}": {
            backup.DEPLOYMENT: core["workflows"],
            "nautionette.package": package,
        }
    }
    for name in backup.CORE | dynamic.keys():
        (path / "datasets" / name).mkdir(parents=True)
    pg = path / "datasets" / "postgres-data"
    (pg / "PG_VERSION").write_text("17\n")
    for name in ("global", "pg_tblspc", "pg_wal"):
        (pg / name).mkdir()
    (pg / "global" / "pg_control").write_bytes(b"not a test of PostgreSQL's binary format")
    (path / "datasets" / "backend-data" / "fixture").write_bytes(b"backup fixture")
    datasets = {name: backup.fingerprint(path / "datasets" / name) for name in backup.CORE | dynamic.keys()}
    manifest = {
        "format": 2,
        "fingerprint": "tree-v1",
        "id": path.name,
        "created_at": "2026-01-01T00:00:00+00:00",
        "app": "offline",
        "environment": "drill",
        "release": "v1.2.3",
        "core": core,
        "dynamic": dynamic,
        "datasets": datasets,
        "bytes": sum(row["bytes"] for row in datasets.values()),
        "postgres": {"kind": "physical", "major": "17", "image_id": IMAGE, "sealed": True},
    }
    write(path, manifest)
    return path, manifest


def write(path, manifest):
    (path / "manifest.json").write_text(json.dumps(manifest))


def test_verify_and_detect_content_corruption(point):
    path, manifest = point
    assert backup.verify(path) == manifest
    (path / "datasets" / "backend-data" / "fixture").write_bytes(b"backup fixTure")
    with pytest.raises(backup.Rejected, match="checksum mismatch: backend-data"):
        backup.verify(path)


def test_tree_digest_never_follows_symlinks_and_detects_metadata(tmp_path):
    root = tmp_path / "dataset"
    root.mkdir()
    inside, outside = root / "file", tmp_path / "outside"
    inside.write_bytes(b"inside")
    outside.write_bytes(b"outside")
    (root / "symbolic").symlink_to(outside)
    os.link(inside, root / "hard")
    digest = backup.fingerprint(root)
    assert digest["bytes"] == inside.stat().st_size
    outside.write_bytes(b"changed outside")
    assert backup.fingerprint(root) == digest
    inside.chmod(0o600)
    assert backup.fingerprint(root) != digest
    os.link(inside, tmp_path / "cross")
    with pytest.raises(backup.Rejected, match="Hardlink points outside"):
        backup.fingerprint(root)


def test_fingerprint_rejects_special_files(tmp_path):
    os.mkfifo(tmp_path / "writer.fifo")
    with pytest.raises(backup.Rejected, match="special file"):
        backup.fingerprint(tmp_path)


@pytest.mark.parametrize(
    "case", ["legacy", "traversal", "duplicate", "missing", "unknown", "labels", "unsealed"]
)
def test_bad_manifests(point, case):
    path, manifest = point
    if case == "legacy":
        manifest["format"] = 1
    elif case == "traversal":
        manifest["core"]["workflows"] = "../../etc"
    elif case == "duplicate":
        file = path / "manifest.json"
        file.write_text('{"format": 2,' + file.read_text()[1:])
        with pytest.raises(backup.Rejected, match="Duplicate manifest field"):
            backup.verify(path)
        return
    elif case == "missing":
        del manifest["datasets"]["chat-sessions"]
    elif case == "unknown":
        (path / "datasets" / "unknown").mkdir()
    elif case == "labels":
        next(iter(manifest["dynamic"].values()))[backup.DEPLOYMENT] = "another deployment"
    else:
        manifest["postgres"]["sealed"] = False
    write(path, manifest)
    with pytest.raises(backup.Rejected):
        backup.verify(path)


@pytest.mark.parametrize("item", ["manifest.json", "datasets", "datasets/workflows"])
def test_layout_rejects_symlink(point, item):
    path, _ = point
    original = path / item
    elsewhere = path.parent / "stolen"
    original.rename(elsewhere)
    original.symlink_to(elsewhere)
    with pytest.raises(backup.Rejected):
        backup.verify(path)


@pytest.mark.parametrize(
    ("item", "pattern"), [("postmaster.pid", "not sealed"), ("pg_tblspc/oid", "tablespaces")]
)
def test_postgres_preflight_does_not_trust_manifest_alone(point, item, pattern):
    path, manifest = point
    data = path / "datasets" / "postgres-data"
    (data / item).write_text("hazard")
    entry = manifest["datasets"]["postgres-data"]
    manifest["bytes"] -= entry["bytes"]
    manifest["datasets"]["postgres-data"] = backup.fingerprint(data)
    manifest["bytes"] += manifest["datasets"]["postgres-data"]["bytes"]
    write(path, manifest)
    with pytest.raises(backup.Rejected, match=pattern):
        backup.verify(path)


@pytest.fixture
def engine(tmp_path, point, monkeypatch):
    path, manifest = point
    engine = tmp_path / "engine"
    (engine / "volumes").mkdir(parents=True)
    volumes, containers = {}, []

    def docker(*args):
        if args[0] == "info":
            return json.dumps({"OSType": "linux", "DockerRootDir": str(engine), "SecurityOptions": []})
        if args[:2] == ("image", "inspect"):
            return IMAGE if args[-1] == "rehearsal:dev" else "different image"
        if args[:2] == ("volume", "ls"):
            return "\n".join(volumes)
        if args[:2] == ("volume", "inspect"):
            return json.dumps([volumes[n] for n in args[2:]])
        if args[0] == "ps":
            return "\n".join(f"container-{i}" for i in range(len(containers)))
        if args[0] == "inspect":
            return json.dumps(containers)
        pytest.fail(f"Unexpected Docker mutation: {args[:2]}")

    def add_volume(name, labels):
        data = engine / "volumes" / name / "_data"
        data.mkdir(parents=True)
        volumes[name] = {
            "Name": name,
            "Labels": labels,
            "Scope": "local",
            "Driver": "local",
            "Mountpoint": str(data),
        }
        return data

    monkeypatch.setattr(backup, "docker", docker)
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda _: SimpleNamespace(free=2 * backup.RESERVE))
    return path, manifest, engine, add_volume, containers


def test_preflight_passes_for_missing_and_correctly_labeled_empty_volumes(engine):
    path, manifest, root, add, _ = engine
    name = manifest["core"]["workflows"]
    add(name, backup.requested_volumes(manifest)[name])
    result, targets, rows = backup.preflight(path, manifest, "rehearsal:dev")
    assert result == root
    assert targets.keys() == backup.requested_volumes(manifest).keys()
    assert rows.keys() == {name}


@pytest.mark.parametrize(
    "case", ["foreign", "nonempty", "writer", "stopped", "bind", "dynamic", "wrong-image", "low-space"]
)
def test_preflight_rejects_hazards(engine, monkeypatch, case):
    path, manifest, root, add, containers = engine
    name = manifest["core"]["workflows"]
    labels = backup.requested_volumes(manifest)[name]
    image = "rehearsal:dev"
    if case == "foreign":
        add(name, {**labels, backup.PROJECT_LABEL: "somebody-else"})
    elif case == "nonempty":
        (add(name, labels) / "important").write_bytes(b"leave it alone")
    elif case == "writer":
        containers.append({"Config": {}, "Mounts": [{"Name": name}]})
    elif case == "stopped":
        containers.append(
            {"Config": {"Labels": {backup.PROJECT_LABEL: manifest["app"]}}, "State": {"Status": "exited"}}
        )
    elif case == "bind":
        containers.append({"Config": {}, "Mounts": [{"Source": str(root)}]})
    elif case == "dynamic":
        add("nautionette-artcraft-unknown", {backup.DEPLOYMENT: name})
    elif case == "wrong-image":
        image = "other:dev"
    elif case == "low-space":
        monkeypatch.setattr(backup.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(backup.Rejected):
        backup.preflight(path, manifest, image)


@pytest.mark.parametrize("state", ["shut down", "in production", "shut down in recovery", ""])
def test_postgres_restore_checks_clean_shutdown_with_original_image(point, monkeypatch, state):
    path, _ = point

    def control(*args, strict_stderr):
        assert strict_stderr
        assert args[0] == "run" and args[-2] == IMAGE
        assert {"--network=none", "--read-only", "--pull=never"} <= set(args)
        assert args[args.index("--mount") + 1].endswith(",target=/var/lib/postgresql/data,readonly")
        return f"Database cluster state: {state}" if state else "unknown"

    monkeypatch.setattr(backup, "docker", control)
    if state == "shut down":
        backup.check_postgres_shutdown(path, IMAGE)
    else:
        with pytest.raises(backup.Rejected, match="clean primary shutdown"):
            backup.check_postgres_shutdown(path, IMAGE)


def test_restore_copies_only_after_checks_and_never_starts_stack(engine, monkeypatch, tmp_path):
    path, manifest, _root, add, _ = engine
    expected = backup.requested_volumes(manifest)
    events = []
    docker = backup.docker

    def simulated_docker(*args):
        if args[:2] == ("volume", "create"):
            name = args[-1]
            fields = dict(args[i + 1].split("=", 1) for i, flag in enumerate(args) if flag == "--label")
            assert fields == expected[name]
            add(name, fields)
            events.append("create")
            return name
        return docker(*args)

    def copy(tool, flags, ids, end_options, source, target, **kwargs):
        assert (tool, flags, ids, end_options) == ("/usr/bin/rsync", "-aHAXS", "--numeric-ids", "--")
        assert events[: len(expected) + 1] == ["pg"] + ["create"] * len(expected)
        backup.shutil.copytree(source, target, dirs_exist_ok=True, symlinks=True)
        events.append("copy")

    monkeypatch.setattr(backup, "LOCK", tmp_path / "lock")
    monkeypatch.setattr(backup, "private", lambda _: None)
    monkeypatch.setattr(backup.os, "geteuid", lambda: 0)
    monkeypatch.setattr(backup.os, "sync", lambda: events.append("sync"))
    monkeypatch.setattr(backup, "docker", simulated_docker)
    monkeypatch.setattr(backup, "command", copy)
    monkeypatch.setattr(backup, "check_postgres_shutdown", lambda *_: events.append("pg"))
    args = dict(project="offline", environment="drill", release="v1.2.3", postgres_image="rehearsal:dev")
    with pytest.raises(backup.Rejected, match="exact snapshot ID"):
        backup.restore(path, confirmed="incorrect", **args)
    with pytest.raises(backup.Rejected, match="Target project"):
        backup.restore(path, confirmed=path.name, **{**args, "project": "wrong"})
    assert not events
    assert backup.restore(path, confirmed=path.name, **args) == manifest
    assert events.count("copy") == len(expected) and events[-1] == "sync"


def test_cli_verification_is_docker_free(point, monkeypatch, capsys):
    path, _ = point
    monkeypatch.setattr(backup.sys, "argv", ["backup_restore", "verify", str(path)])
    monkeypatch.setattr(backup, "docker", lambda *args: pytest.fail("offline verification called Docker"))
    assert backup.main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "verified"

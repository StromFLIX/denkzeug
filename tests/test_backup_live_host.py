import fcntl
import json
import os
import shutil
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

import pytest

from scripts import backup_live_host as live
from scripts import backup_seal

JOB = "a" * 32
PROJECT = "capture-fixture"
ENV = "development"


def make_container(i, service, project=PROJECT):
    return {
        "Id": f"{i:064x}",
        "Name": f"/{project}-{service}-{i}",
        "Image": f"sha256:{i:064x}",
        "Config": {
            "Labels": {live.restore.PROJECT_LABEL: project, "com.docker.compose.service": service},
            "Env": [],
        },
        "HostConfig": {"RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0}},
        "State": {
            "Status": "running",
            "Running": True,
            "Paused": False,
            "OOMKilled": False,
            "Health": {"Status": "healthy"},
            "StartedAt": "original",
            "FinishedAt": "never",
        },
        "NetworkSettings": {"Networks": {}},
        "Mounts": [],
    }


class DockerHost:
    def __init__(self, path):
        self.engine = path / "docker"
        self.engine.mkdir()
        self.state = path / "state"
        self.state.mkdir(mode=0o700)
        self.points = path / "points"
        self.points.mkdir(mode=0o700)
        self.root = self.points / JOB
        self.members = {s: make_container(i, s) for i, s in enumerate((*live.STOP, "backend"), 1)}
        self.other_worker = make_container(20, "worker")
        self.other_worker["HostConfig"]["RestartPolicy"] = {"Name": "on-failure", "MaximumRetryCount": 5}
        self.rows = {r["Id"]: r for r in [*self.members.values(), self.other_worker]}
        self.members["postgres"]["NetworkSettings"]["Networks"]["data"] = {"NetworkID": "pg-only"}
        self.volumes = {}
        self.paths = {}
        self.events = []
        self.mutations = []
        self.exit_codes = {"workflow-mcp": 143}
        self.before = lambda *_: None
        self.after = lambda *_: None
        for key, (service, dest) in live.storage.DATASETS.items():
            name = self.add_volume(key)
            self.members[service]["Mounts"].append(self.mount(name, dest))
            (self.paths[name] / "asset").write_bytes(b"original")
        self.namespace = f"{PROJECT}_{'workflows'}"
        self.package = live._dynamic_prefixes(self.namespace)[0] + "b" * 32
        self.add_volume(
            None,
            self.package,
            {
                live.restore.DEPLOYMENT: self.namespace,
                "nautionette.package": "b" * 32,
            },
        )
        self.control = path / "admission"
        self.control.mkdir(mode=0o700)
        backend = self.members["backend"]
        backend["Config"]["Env"] = [
            f"APP_ENVIRONMENT={ENV}",
            "APP_VERSION=951a61a",
            "APP_RELEASE_TAG=v1.2.3",
            "BACKUP_CONTROL_DIR=/admission",
        ]
        backend["Mounts"].extend(
            [
                dict(Type="bind", Source=str(self.control), Destination="/admission", RW=True),
                self.mount(f"{PROJECT}_maxio-data", "/output-storage", rw=False),
            ]
        )
        self.members["docker-broker"]["Config"]["Env"] = [f"WORKFLOWS_VOLUME={self.namespace}"]
        (self.control / "phase").write_text("read-only")
        (self.control / "job.json").write_text(json.dumps({"id": JOB, "status": "capturing"}))
        for lock in ("coordinator.lock", "work.lock", "mutation.lock"):
            (self.control / lock).touch()

    def add_volume(self, logical, name=None, labels=None):
        name = name or f"{PROJECT}_{logical}"
        labels = labels or {live.restore.PROJECT_LABEL: PROJECT, live.restore.VOLUME_LABEL: logical}
        path = self.engine / "volumes" / name / "_data"
        path.mkdir(parents=True)
        self.paths[name] = path
        self.volumes[name] = dict(
            Name=name,
            Driver="local",
            Scope="local",
            Options=None,
            Labels=labels,
            Mountpoint=str(path),
            CreatedAt="then",
        )
        return name

    def mount(self, name, destination, *, rw=True):
        return dict(Name=name, Type="volume", Source=str(self.paths[name]), Destination=destination, RW=rw)

    def foreign(self):
        row = make_container(100, "external", "other")
        self.rows[row["Id"]] = row
        return row

    @contextmanager
    def drained(self):
        with ExitStack() as stack:
            for name in ("coordinator.lock", "work.lock", "mutation.lock"):
                stream = stack.enter_context((self.control / name).open("rb"))
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def docker(self, *args, timeout=120):
        match args:
            case ("info", *_):
                return json.dumps(dict(OSType="linux", DockerRootDir=str(self.engine)))
            case ("ps", *_):
                return "\n".join(self.rows)
            case ("inspect", *ids):
                return json.dumps([self.rows[i] for i in ids])
            case ("volume", "ls", "-q"):
                return "\n".join(self.volumes)
            case ("volume", "ls", "-q", "--filter", filter_arg):
                key, value = filter_arg.removeprefix("label=").split("=", 1)
                return "\n".join(n for n, v in self.volumes.items() if v["Labels"].get(key) == value)
            case ("volume", "inspect", *names):
                return json.dumps([self.volumes[n] for n in names])
            case ("events", *_):
                return "\n".join(map(json.dumps, self.events))
            case ("start" | "stop" | "update", *flags, cid):
                action = args[0]
                self.before(action, cid)
                row = self.rows[cid]
                service = live.storage.service(row)
                self.mutations.append((action, service, cid, tuple(flags), timeout))
                if action == "start":
                    row["State"].update(Status="running", Running=True, StartedAt="restarted")
                elif action == "stop":
                    assert row["HostConfig"]["RestartPolicy"]["Name"] == "no"
                    row["State"].update(
                        Status="exited",
                        Running=False,
                        FinishedAt="stopped",
                        ExitCode=self.exit_codes.get(service, 0),
                    )
                else:
                    value, _, retries = flags[0].removeprefix("--restart=").partition(":")
                    row["HostConfig"]["RestartPolicy"] = {
                        "Name": value,
                        "MaximumRetryCount": int(retries or 0),
                    }
                self.after(action, cid)
                return ""
            case _:
                pytest.fail(f"Unexpected host command: {args}")

    def capture(self):
        controller = live.HostCapture(self.state, PROJECT, ENV, control=self.control)
        with self.drained():
            controller.capture(JOB, self.root)

    def writer(self, kind):
        row = self.foreign()
        if kind == "named":
            row["Mounts"] = [self.mount(self.package, "/data")]
        elif kind == "parent-bind":
            row["Mounts"] = [dict(Type="bind", Source=str(self.engine), Destination="/data", RW=True)]
        elif kind == "child-bind":
            row["Mounts"] = [
                dict(
                    Type="bind",
                    Source=str(self.paths[self.namespace] / "asset"),
                    Destination="/data",
                    RW=True,
                )
            ]
        elif kind == "database-network":
            row["NetworkSettings"]["Networks"]["data"] = {}
        elif kind == "shared-network-namespace":
            row["HostConfig"]["NetworkMode"] = "container:" + self.members["temporal"]["Id"]
        elif kind == "broker-job":
            row["Config"]["Labels"][live.restore.DEPLOYMENT] = self.namespace
        elif kind == "disabled-restarting":
            row["State"].update(Status="exited", Running=False)
            row["Mounts"] = [self.mount(self.package, "/data")]
        else:
            pytest.fail(f"Unknown foreign writer {kind}")
        return row


@pytest.fixture
def host(tmp_path, monkeypatch):
    host = DockerHost(tmp_path)
    refresh = tmp_path / "refresh"
    refresh.mkdir(mode=0o700)
    monkeypatch.setattr(live.storage, "ROOT", refresh)
    monkeypatch.setattr(live.restore, "LOCK", tmp_path / "restore")
    # Keep actual flock, file and atomic journal behavior when running unprivileged.
    monkeypatch.setattr(live.os, "geteuid", lambda: 0)
    monkeypatch.setattr(live.restore, "private", lambda path: live.restore.directory(path))
    monkeypatch.setattr(live, "_docker", host.docker)
    monkeypatch.setattr(live, "seal", seal_fixture)
    return host


@pytest.fixture
def controller(host):
    return live.HostCapture(host.state, PROJECT, ENV, control=host.control)


def seal_fixture(root, *, verify_fence, **kwargs):
    verify_fence()
    root.mkdir(mode=0o700)
    (root / "manifest.json").write_text("sealed fixture")
    verify_fence()


def test_inventory_core_and_dynamic_sizes_only(host, controller):
    rows = controller.datasets()
    assert rows == controller.inventory()
    assert {r["name"] for r in rows} == live.restore.CORE | {host.package}
    assert all(
        r.keys() == {"name", "bytes", "entries"} and r["entries"] > 0 and r["bytes"] >= 0 for r in rows
    )
    assert not host.mutations


def test_lifecycle_guards_capture_and_recovers_exact_ids(host, controller, monkeypatch):
    initial_policies = {cid: live._restart(row) for cid, row in host.rows.items()}
    seen = []

    def seal(root, *, verify_fence, **kwargs):
        seen.append(kwargs)
        assert host.members["backend"]["State"]["Running"]
        assert all(not row["State"]["Running"] for svc, row in host.members.items() if svc != "backend")
        tx = json.loads((host.state / live.JOURNAL).read_text())
        assert {item["id"] for item in tx["services"]} == set(host.rows) - {host.members["backend"]["Id"]}
        assert all(item["step"] == "stopped" for item in tx["services"])
        assert (controller._guard / live.MARKER).exists()
        with pytest.raises(BlockingIOError), live.backup_host.maintenance_lock(blocking=False):
            pytest.fail("maintenance lock was not held")
        with (live.restore.LOCK / "restore.lock").open("a") as lock, pytest.raises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seal_fixture(root, verify_fence=verify_fence)

    monkeypatch.setattr(live, "seal", seal)
    host.capture()
    assert seen[0]["core"].keys() == live.restore.CORE
    assert set(seen[0]["dynamic"]) == {host.package}
    assert seen[0]["postgres_image"] == host.members["postgres"]["Image"]
    assert seen[0]["release"] == "v1.2.3"
    assert (host.root / "manifest.json").is_file()
    assert [svc for op, svc, *_ in host.mutations if op == "stop"] == [
        "docker-broker",
        "worker",
        "worker",
        "agentgateway",
        "workflow-mcp",
        "temporal",
        "maxio",
        "postgres",
    ]
    assert [svc for op, svc, *_ in host.mutations if op == "start"] == [
        "postgres",
        "temporal",
        "maxio",
        "workflow-mcp",
        "agentgateway",
        "worker",
        "worker",
        "docker-broker",
    ]
    assert all(flags[-2:] == ("--time", "-1") for op, _, _, flags, _ in host.mutations if op == "stop")
    assert any(
        flags[:2] == ("--signal", "SIGINT")
        for op, svc, _, flags, _ in host.mutations
        if op == "stop" and svc == "maxio"
    )
    assert all(live._ready(row) for row in host.rows.values())
    assert {cid: live._restart(row) for cid, row in host.rows.items()} == initial_policies
    assert not (host.state / live.JOURNAL).exists()
    controller.release(JOB)
    controller.release(JOB)
    assert host.root.exists()


@pytest.mark.parametrize("mutation", ["no-leases", "wrong-phase", "wrong-job", "wrong-status"])
def test_admission_is_verified_before_side_effects(host, controller, mutation):
    if mutation == "no-leases":
        with pytest.raises(live.restore.Rejected, match="exclusive"):
            controller.capture(JOB, host.root)
    else:
        if mutation == "wrong-phase":
            (host.control / "phase").write_text("draining")
        else:
            (host.control / "job.json").write_text(
                json.dumps(
                    {
                        "id": "b" * 32 if mutation == "wrong-job" else JOB,
                        "status": "queued" if mutation == "wrong-status" else "capturing",
                    }
                )
            )
        with pytest.raises(live.restore.Rejected, match="admission"):
            host.capture()
    assert not host.mutations


@pytest.mark.parametrize(
    "kind",
    [
        "named",
        "parent-bind",
        "child-bind",
        "database-network",
        "shared-network-namespace",
        "broker-job",
        "disabled-restarting",
    ],
)
def test_foreign_writer_rejected_before_shutdown(host, kind):
    host.writer(kind)
    with pytest.raises(live.restore.Rejected, match="foreign|installer"):
        host.capture()
    assert not host.mutations


@pytest.mark.parametrize(
    "kind", ["mislabeled", "unrecognized", "nonlocal", "backing-volume", "backend-dynamic"]
)
def test_bad_storage_inventory_rejected(host, kind):
    if kind == "mislabeled":
        host.volumes[host.package]["Labels"] = {"unrelated": "value"}
    elif kind == "unrecognized":
        host.add_volume(None, "unexpected-writer-volume", {live.restore.DEPLOYMENT: host.namespace})
    elif kind == "nonlocal":
        host.volumes[host.namespace]["Options"] = {"type": "nfs"}
    elif kind == "backing-volume":
        host.members["backend"]["Mounts"][-1]["RW"] = True
    else:
        host.members["backend"]["Mounts"].append(host.mount(host.package, "/unexpected"))
    with pytest.raises(live.restore.Rejected):
        host.capture()
    assert not host.mutations


@pytest.mark.parametrize(
    "fault", ["foreign", "file", "descriptor", "short-lived", "overflow", "backend-restart"]
)
def test_late_failure_leaves_no_snapshot(host, controller, monkeypatch, fault):
    def seal(root, *, verify_fence, **kwargs):
        seal_fixture(root, verify_fence=verify_fence)
        # Inject after the sealer's own last check, before the controller's pre-release check.
        if fault == "foreign":
            host.writer("child-bind")
        elif fault == "file":
            path = host.paths[host.namespace] / "asset"
            info = path.stat()
            path.write_bytes(b"tampered")
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        elif fault == "descriptor":
            host.volumes[host.package]["CreatedAt"] = "different"
        elif fault == "backend-restart":
            host.members["backend"]["State"]["StartedAt"] = "different"
        else:
            host.events = [
                {
                    "Type": "container",
                    "Action": "start",
                    "Actor": {
                        "ID": "transient",
                        "Attributes": {"image": "writer"},
                    },
                }
            ] * (256 if fault == "overflow" else 1)

    monkeypatch.setattr(live, "seal", seal)
    with pytest.raises(live.restore.Rejected):
        host.capture()
    assert not host.root.exists()
    if fault in {"foreign", "descriptor"}:
        assert (host.state / live.JOURNAL).exists()
        assert (controller._guard / live.MARKER).exists()
        assert not any(row[0] == "start" for row in host.mutations)
    else:
        assert not (host.state / live.JOURNAL).exists()


def test_expected_postgres_helper_and_sqlite_shm_do_not_break_fence(host, monkeypatch):
    def seal(root, *, verify_fence, postgres_image, **kwargs):
        backend = host.members["backend"]
        backend["Config"]["Healthcheck"] = {"Test": ["CMD", "curl", "/healthz"]}
        host.events.extend(
            container_event(action, backend["Id"], backend["Image"])
            for action in ("exec_create: curl /healthz", "exec_start: curl /healthz", "exec_die")
        )
        host.events.extend(postgres_events(postgres_image))
        (host.paths[f"{PROJECT}_backend-data"] / "nautionette.db-shm").write_bytes(b"locks")
        seal_fixture(root, verify_fence=verify_fence)

    monkeypatch.setattr(live, "seal", seal)
    host.capture()
    assert host.root.exists()


@pytest.mark.parametrize("modify_bytes", [False, True])
def test_wal_fence_tolerates_noop_chown_but_not_changed_bytes(host, monkeypatch, modify_bytes):
    wal = host.paths[f"{PROJECT}_backend-data"] / "nautionette.db-wal"
    wal.write_bytes(b"original")

    def seal(root, *, verify_fence, **kwargs):
        before = wal.stat()
        if modify_bytes:
            wal.write_bytes(b"modified")
        os.utime(wal, ns=(before.st_atime_ns, before.st_mtime_ns))
        seal_fixture(root, verify_fence=verify_fence)

    monkeypatch.setattr(live, "seal", seal)
    if modify_bytes:
        with pytest.raises(live.restore.Rejected, match="backend-data"):
            host.capture()
    else:
        host.capture()
        assert host.root.exists()


def container_event(action, cid, image, **attrs):
    return {
        "Type": "container",
        "Action": action,
        "Actor": {"ID": cid, "Attributes": {"image": image, **attrs}},
    }


def postgres_events(image, cid="pg-check-helper"):
    return [
        container_event("create", cid, image),
        container_event("start", cid, image),
        container_event("die", cid, image, exitCode="0"),
    ]


def test_same_postgres_image_does_not_exempt_incomplete_helper(host, monkeypatch):
    def seal(root, *, verify_fence, postgres_image, **kwargs):
        host.events.extend(postgres_events(postgres_image)[:-1])
        seal_fixture(root, verify_fence=verify_fence)

    monkeypatch.setattr(live, "seal", seal)
    with pytest.raises(live.restore.Rejected, match="verification helper lifecycle"):
        host.capture()
    assert not host.root.exists()
    assert all(live._ready(row) for row in host.rows.values())


def test_backend_ad_hoc_exec_is_not_a_health_check(host, monkeypatch):
    def seal(root, *, verify_fence, **kwargs):
        backend = host.members["backend"]
        backend["Config"]["Healthcheck"] = {"Test": ["CMD", "curl", "/healthz"]}
        host.events.append(container_event("exec_start: python write.py", backend["Id"], backend["Image"]))
        seal_fixture(root, verify_fence=verify_fence)

    monkeypatch.setattr(live, "seal", seal)
    with pytest.raises(live.restore.Rejected, match="Docker changed a protected service"):
        host.capture()
    assert not host.root.exists()


def test_capture_uses_real_sealer_and_includes_committed_sqlite_wal(host, monkeypatch):
    def transfer(source, target):
        shutil.copytree(source, target, symlinks=True, dirs_exist_ok=True)

    def rsync(*args, timeout):
        source, target = (Path(arg) for arg in args[-2:])
        shutil.copytree(source, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("nautionette.db*"))
        return ""

    def pg_control(root, image):
        assert image == host.members["postgres"]["Image"]
        assert not host.members["postgres"]["State"]["Running"]
        host.events.extend(postgres_events(image))

    monkeypatch.setattr(live, "seal", backup_seal.seal)
    monkeypatch.setattr(backup_seal, "transfer", transfer)
    monkeypatch.setattr(live.restore, "command", rsync)
    monkeypatch.setattr(live.restore, "check_postgres_shutdown", pg_control)
    monkeypatch.setattr(live.os, "sync", lambda: None)
    pg = host.paths[f"{PROJECT}_postgres-data"]
    for name in ("pg_wal", "pg_tblspc", "global"):
        (pg / name).mkdir()
    (pg / "PG_VERSION").write_text("17\n")
    (pg / "global" / "pg_control").write_bytes(b"PostgreSQL control fixture")
    source = host.paths[f"{PROJECT}_backend-data"] / "nautionette.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE demo (payload TEXT)")
        conn.execute("INSERT INTO demo VALUES ('committed WAL')")
        conn.commit()
        assert source.with_name("nautionette.db-wal").stat().st_size > 0
        host.capture()
    assert live.restore.verify(host.root)["dynamic"] == {host.package: host.volumes[host.package]["Labels"]}
    database = host.root / "datasets/backend-data/nautionette.db"
    assert not database.with_name("nautionette.db-wal").exists()
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("SELECT payload FROM demo").fetchall() == [("committed WAL",)]


def test_unclean_shutdown_refuses_capture_but_restores_stack(host):
    host.exit_codes["maxio"] = 137
    with pytest.raises(live.restore.Rejected, match="did not shut down cleanly"):
        host.capture()
    assert not host.root.exists()
    assert all(live._ready(row) for row in host.rows.values())
    assert not (host.state / live.JOURNAL).exists()


def test_recovery_checks_job_and_never_targets_replacement(host, controller):
    def no_restart(op, cid):
        if op == "start" and cid == host.members["temporal"]["Id"]:
            raise RuntimeError("start failed")

    host.before = no_restart
    with pytest.raises(RuntimeError, match="start failed"):
        host.capture()
    assert not host.root.exists()
    assert (host.state / live.JOURNAL).exists()
    with pytest.raises(live.restore.Rejected, match="belongs to another job"):
        controller.release("b" * 32)
    before = len(host.mutations)
    old = host.members["temporal"]
    del host.rows[old["Id"]]
    replacement = make_container(25, "temporal")
    host.rows[replacement["Id"]] = replacement
    with pytest.raises(live.restore.Rejected, match="identity changed"):
        controller.release(JOB)
    assert len(host.mutations) == before
    del host.rows[replacement["Id"]]
    host.rows[old["Id"]] = old
    host.before = lambda *_: None
    live.HostCapture(host.state, PROJECT, ENV, control=host.control).release(JOB)
    assert all(live._ready(row) for row in host.rows.values())
    assert not (host.state / live.JOURNAL).exists()
    assert not (controller._guard / live.MARKER).exists()


def test_release_blocks_when_interrupted_copy_might_still_run(host, controller, monkeypatch):
    original = controller._save

    def lose_process(tx):
        original(tx)
        if tx["phase"] == "sealing":
            raise SystemExit("interrupted")

    monkeypatch.setattr(controller, "_save", lose_process)
    with host.drained(), pytest.raises(live.restore.Rejected, match="interrupted during copy"):
        controller.capture(JOB, host.root)
    restarted_controller = live.HostCapture(host.state, PROJECT, ENV, control=host.control)
    with pytest.raises(live.restore.Rejected, match="interrupted during copy"):
        restarted_controller.release(JOB)
    assert (host.state / live.JOURNAL).exists()
    old_boot = live._boot()
    monkeypatch.setattr(live, "_boot", lambda: old_boot + "-new")
    restarted_controller.release(JOB)
    assert not (host.state / live.JOURNAL).exists()


def test_interrupted_stop_holds_guard_until_exit_is_observed(host, controller):
    broker = host.members["docker-broker"]

    def stop_in_flight(op, cid):
        if op == "stop" and cid == broker["Id"]:
            raise live.restore.Rejected("Docker stop timed out")

    host.before = stop_in_flight
    with pytest.raises(live.restore.Rejected, match="shutdown is not settled"):
        host.capture()
    with pytest.raises(live.restore.Rejected, match="shutdown is not settled"):
        controller.release(JOB)
    assert (controller._guard / live.MARKER).exists()
    assert all(op != "start" for op, *_ in host.mutations)
    broker["State"].update(Status="exited", Running=False, ExitCode=0, FinishedAt="stopped late")
    controller.release(JOB)
    assert all(live._ready(row) for row in host.rows.values())
    assert not (host.state / live.JOURNAL).exists()


def test_missing_guard_does_not_authorize_restarting_services(host, controller):
    def lose_marker(op, cid):
        if op == "stop":
            (controller._guard / live.MARKER).unlink()

    host.after = lose_marker
    with pytest.raises(live.restore.Rejected, match="maintenance guard is missing"):
        host.capture()
    with pytest.raises(live.restore.Rejected, match="maintenance guard is missing"):
        controller.release(JOB)
    assert all(op != "start" for op, *_ in host.mutations)
    assert (host.state / live.JOURNAL).exists()


def test_refuses_existing_or_misnamed_root(host, controller):
    with pytest.raises(live.restore.Rejected, match="Invalid snapshot job ID"):
        controller.capture(JOB, host.root.with_name("not-the-job"))
    host.root.mkdir()
    (host.root / "existing").touch()
    with pytest.raises(live.restore.Rejected, match="already exists"):
        host.capture()
    assert (host.root / "existing").exists()
    assert not host.mutations

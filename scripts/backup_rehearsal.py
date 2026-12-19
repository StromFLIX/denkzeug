"""Destructive recovery rehearsal on a dedicated, throwaway Linux Docker host (no model keys)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from scripts import backup_restore
from scripts.smoke_auth import NoRedirect, authenticate

COMPOSE_FILE = Path(__file__).resolve().parents[1] / "docker-compose.yaml"
SERVICES = (
    "postgres",
    "temporal",
    "maxio",
    "workflow-mcp",
    "agentgateway",
    "worker",
    "docker-broker",
    "backend",
    "frontend-web",
)
BACKUPS = "/api/settings/backups"
USERNAME = "backup-drill-admin"
MESSAGE = "Chat restored from the seeded point"
ANSWER = "Seeded answer without an external provider"
NATIVE = "Native Pi session fixture"
TITLE = "Backup rehearsal chat"
ARTIFACT = b"backup-rehearsal artifact\x00\n"
ASSET = b"backup-rehearsal retained volume\x00\n"
GATEWAY = """import json, sys, urllib.request
from nautionette_backend import gateway_auth
from nautionette_backend.config import settings

url = settings.gateway_admin_url.rstrip("/") + "/api/config/resources/traffic.route"
headers = gateway_auth.admin_headers()
if sys.argv[1] == "seed":
    payload = {"resources": [{"value": {"name": "backup-drill", "backends": []}}]}
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), method="PUT",
        headers={**headers, "Content-Type": "application/json"})
else:
    request = urllib.request.Request(url, headers=headers)
with urllib.request.urlopen(request, timeout=20) as response:
    assert any(item["id"] == "backup-drill" for item in json.load(response)["resources"])
"""
OUTPUT = b"backup-rehearsal historic binary output\x00\xff\n"
WORKFLOW = """from temporalio import workflow
MANIFEST = {"schema": 1, "name": "backup_rehearsal", "title": "Backup rehearsal",
            "inputs": {"type": "object"}, "outputs": {"type": "object"}, "timeout_minutes": 2}

@workflow.defn(name="backup_rehearsal")
class BackupRehearsal:
    @workflow.run
    async def run(self, params: dict) -> dict:
        return {"notify": False, "marker": "restored workflow"}
"""
SEED = """import hashlib, json, sys, urllib.request, uuid
from pathlib import Path
from nautionette_backend import chat_outputs, pi_package_secrets
from nautionette_backend.db import db

chat, message, answer, output_hex, artifact_hex, native = sys.argv[1:]
turn = uuid.uuid4().hex
db.accept_chat_message(chat, message, turn)
old = bytes.fromhex(output_hex)

def publish(data, extra):
    request_id = uuid.uuid4().hex
    plan = chat_outputs.prepare({**grant, "request_id": request_id, "title": "Retained output",
        "files": [{"name": "payload.bin", "mime_type": "application/octet-stream", "role": "file",
                   "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}], **extra})
    file = plan["files"][0]
    request = urllib.request.Request(file["url"], data=data, headers=file["headers"], method="PUT")
    with urllib.request.urlopen(request, timeout=30) as response:
        assert response.status == 200
    return chat_outputs.publish({**grant, "request_id": request_id, "upload_id": plan["upload_id"]})

with chat_outputs.publication_grant(chat, turn) as grant:
    one = publish(old, {})
    two = publish(b"newer revision only", {"output_id": one["id"], "expected_revision": 1})
    assert two["revision"] == 2

row = db.one("SELECT object_key,data FROM chat_output_files WHERE id=?", (one["files"][0]["id"],))
assert row["object_key"] and row["data"] is None
db.finish_chat_turn(turn, answer, {})
path = Path("/chat-sessions") / chat
path.mkdir(mode=0o700, exist_ok=True)
entries = [{"type": "session", "version": 3, "id": chat},
    {"type": "message", "id": "1", "parentId": None, "message": {"role": "user", "content": native}}]
(path / "session.jsonl").write_text("".join(json.dumps(entry) + "\\n" for entry in entries))
Path("/artifacts/rehearsal.bin").write_bytes(bytes.fromhex(artifact_hex))
ciphertext = pi_package_secrets.seal({"value": "fixture-only"})
Path("/data/rehearsal.encrypted").write_text(ciphertext)
print(json.dumps({"output": one["id"], "file": one["files"][0]["id"]}))
"""


def check(condition: Any, reason: str) -> None:
    if not condition:
        raise RuntimeError(reason)


def until(label: str, read, done, timeout: int = 240):
    deadline = time.monotonic() + timeout
    while True:
        value = read()
        if done(value):
            return value
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Timed out waiting for {label}")
        time.sleep(2)


class Drill:
    def __init__(self, scratch: Path, port: int) -> None:
        self.project = "backupdrill" + uuid.uuid4().hex[:12]
        self.release = "backup-rehearsal"
        self.environment = "development"
        self.scratch = scratch
        self.snapshots = scratch / "snapshots"
        self.identity = scratch / "age-identity"
        backup_restore.command("/usr/bin/age-keygen", "-o", str(self.identity))
        self.recipient = backup_restore.command("/usr/bin/age-keygen", "-y", str(self.identity))
        self.base = f"http://127.0.0.1:{port}"
        self.token = ""
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.password = secrets.token_urlsafe(36)
        self.bootstrap = secrets.token_urlsafe(36)
        for name, value in (("account-password", self.password), ("bootstrap-password", self.bootstrap)):
            (scratch / name).write_text(value + "\n")
        self.live_root = scratch / "live-capture"
        self.live_root.mkdir(mode=0o700)
        self.env_file = scratch / "compose.env"
        # Only generated test secrets reach containers. No host config, provider keys,
        # existing Compose namespaces, or production integrations are needed.
        self.values = {
            "STACK_NAMESPACE": self.project,
            "APP_VERSION": self.release,
            "APP_RELEASE_TAG": self.release,
            "APP_ENVIRONMENT": self.environment,
            "DENKZEUG_PUBLIC_URL": self.base,
            "DENKZEUG_AUTH_ALLOW_INSECURE_LOCALHOST": "true",
            "DENKZEUG_BOOTSTRAP_ADMIN_EMAIL": "backup-drill@example.test",
            "DENKZEUG_BOOTSTRAP_ADMIN_USERNAME": USERNAME,
            "DENKZEUG_BOOTSTRAP_ADMIN_PASSWORD": self.bootstrap,
            "INTERNAL_TOKEN": secrets.token_urlsafe(48),
            "POSTGRES_PASSWORD": secrets.token_urlsafe(36),
            "MAXIO_ACCESS_KEY": "backup-drill",
            "MAXIO_SECRET_KEY": secrets.token_urlsafe(36),
            "BACKEND_PORT": str(port),
            "BACKEND_CHAT_DRAIN_SECONDS": "10",
            "BACKEND_STOP_GRACE_PERIOD": "60s",
            # Use the broker's normal exact-fingerprint pull path instead of
            # forcing a cold Pi build on every disposable runner.
            "AGENT_IMAGE_REGISTRY_PREFIX": "ghcr.io/stromflix/denkzeug/pi-",
        }
        self.snapshots.mkdir(mode=0o700)
        self.write_env()
        self.compose_args = [
            "compose",
            "--file",
            str(COMPOSE_FILE),
            "--env-file",
            str(self.env_file),
            "--project-name",
            self.project,
        ]

    def write_env(self) -> None:
        self.env_file.write_text("".join(f"{key}={value}\n" for key, value in self.values.items()))

    def docker(self, *args: str, capture: bool = True, timeout: int = 240, stdin: str | None = None) -> str:
        operation = " ".join(args[:2])
        args = ("/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args)
        try:
            # No inspect output/command lines with generated credentials in CI logs.
            result = subprocess.run(  # noqa: S603
                args,
                check=True,
                capture_output=capture,
                text=True,
                input=stdin,
                timeout=timeout,
                env={
                    "PATH": "/usr/local/bin:/usr/bin:/bin",
                    "HOME": str(self.scratch),
                    "DOCKER_BUILDKIT": "1",
                },
            )
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError(f"Docker operation failed: {operation}") from None
        return result.stdout.strip() if capture else ""

    def wait_compose(self, phase: str, *services: str, seconds: int = 360) -> None:
        print(f"Rehearsal: {phase}", flush=True)
        try:
            self.compose(
                "up",
                "--detach",
                "--no-build",
                "--wait",
                "--wait-timeout",
                str(seconds),
                *services,
                timeout=seconds + 30,
            )
        except RuntimeError as exc:
            # Project-scoped state only, not environment, commands or service logs.
            states = []
            try:
                output = self.compose("ps", "--all", "--format", "json", timeout=15)
                rows = json.loads(output) if output.startswith("[") else map(json.loads, output.splitlines())
                states = [
                    f"{row['Service']}={row['State']}/{row['Health'] or 'n/a'} (exit {row['ExitCode']})"
                    for row in rows
                    if row["Service"] in SERVICES
                ]
            except (RuntimeError, ValueError, KeyError, TypeError):
                pass
            detail = "; ".join(states) or "service state unavailable"
            raise RuntimeError(f"{phase} failed the Compose readiness gate: {detail}") from exc

    def compose(self, *args: str, **kwargs) -> str:
        try:
            return self.docker(*self.compose_args, *args, **kwargs)
        except RuntimeError:
            operation = args[2] if args[:2] == ("--profile", "maintenance") else args[0]
            raise RuntimeError(f"Compose {operation} failed on the disposable stack") from None

    def api(self, path: str, method: str = "GET", payload: Any = None, *, binary: bool = False):
        req = urllib.request.Request(  # noqa: S310 - generated loopback address; redirects and proxies disabled
            self.base + path,
            method=method,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"},
        )
        try:
            with self.opener.open(req, timeout=180) as response:
                data = response.read()
                return data if binary else json.loads(data)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{method} {path} failed (HTTP {exc.code})") from None

    def healthy(self) -> bool:
        try:
            self.api("/healthz", binary=True)
            return True
        except (OSError, RuntimeError):
            return False

    def login(self, *, initialize: bool = False) -> None:
        self.token = authenticate(self.base, USERNAME, self.scratch, initialize=initialize)

    def up(self) -> None:
        # Broker readiness includes image preparation on a cold host.
        self.wait_compose("application services", *SERVICES, seconds=900)
        until("backend readiness", self.healthy, bool)

    def run_history(self, run: str) -> None:
        history = self.api(f"/api/runs/{run}/history")
        check(history["status"] == "completed", "Temporal history is not completed")
        check(
            history["history_status"] == "available" and bool(history["events"]),
            "Temporal history did not survive",
        )
        check(
            (history.get("result") or {}).get("marker") == "restored workflow",
            "Workflow result did not survive",
        )

    def run_workflow(self) -> str:
        run = self.api("/api/workflows/backup_rehearsal/run", "POST", {"input": {}})["workflow_id"]
        until(
            "Temporal workflow completion",
            lambda: self.api(f"/api/runs/{run}"),
            lambda row: str((row.get("temporal") or {}).get("status", "")).upper() == "COMPLETED",
        )
        self.run_history(run)
        return run

    def create_dynamic(self) -> list[str]:
        namespace = self.project + "-workflows"
        ns = hashlib.sha256(namespace.encode()).hexdigest()[:12]
        release = {
            "app": "photocraft",
            "arch": {"x86_64": "x86_64", "aarch64": "aarch64"}[os.uname().machine],
            "sha256": hashlib.sha256(ASSET).hexdigest(),
            "version": "1.2.3",
        }
        art = hashlib.sha256(json.dumps(release, sort_keys=True).encode()).hexdigest()[:32]
        pkg = "pkgr_" + uuid.uuid4().hex
        names = []
        for kind, revision, labels in (
            ("package", pkg, {}),
            ("artcraft", art, {f"nautionette.artcraft.{field}": value for field, value in release.items()}),
        ):
            name = f"nautionette-{kind}-{ns}-{revision}"
            labels.update({backup_restore.DEPLOYMENT: namespace, f"nautionette.{kind}": revision})
            args = [part for key, value in labels.items() for part in ("--label", f"{key}={value}")]
            self.docker("volume", "create", *args, name)
            self.docker(
                "run",
                "--rm",
                "--network",
                "none",
                "--user",
                "0",
                "--entrypoint",
                "python",
                "--mount",
                f"type=volume,src={name},dst=/fixture,volume-nocopy",
                f"{self.project}/backend:dev",
                "-c",
                "import os, sys; from pathlib import Path; p=Path('/fixture/marker'); "
                "p.write_bytes(bytes.fromhex(sys.argv[1])); os.link(p,p.with_name('hardlink')); "
                "p.with_name('symlink').symlink_to('marker'); os.setxattr(p,'user.rehearsal',b'ok')",
                ASSET.hex(),
            )
            names.append(name)
        return names

    def capture(self) -> tuple[Path, str]:
        overview = self.api(BACKUPS)
        check(overview["available"], "In-app capture is not configured in this Compose deployment")
        self.api("/api/auth/reauth", "POST", {"password": self.password})
        estimate = self.api(BACKUPS + "/estimate?destination=download")
        check(estimate["fits"], "Not enough space for the seeded backup")
        submitted = self.api(
            BACKUPS + "/jobs", "POST", {"destination": "download", "recipient": self.recipient}
        )

        def job():
            try:
                attempt = self.api(BACKUPS).get("job") or {}
            except (OSError, RuntimeError):
                # Do not resubmit a write if the poll connection disappears.
                return {}
            return attempt if attempt.get("id") == submitted["id"] else {}

        saw_hold = False
        rejected_write = False

        def observe():
            nonlocal saw_hold, rejected_write
            phase = self.api("/api/system/backup-phase")["phase"]
            if phase in {"draining", "read-only"}:
                saw_hold = True
                check(self.healthy(), "Backend stopped serving during the backup hold")
            if phase == "read-only" and not rejected_write:
                try:
                    self.api("/api/chats", "POST", {"title": "Backup hold admission probe"})
                except RuntimeError as exc:
                    check("HTTP 503" in str(exc), "Read-only phase rejected a write for an unexpected reason")
                else:
                    raise RuntimeError("Backend accepted a write during read-only capture")
                rejected_write = True
            return job()

        completed = until(
            "in-app backup capture",
            observe,
            lambda item: item.get("status") in {"ready", "failed"},
            timeout=900,
        )
        check(saw_hold, "The backup never exposed a maintenance phase")
        reason = completed.get("message") or "No job diagnostic"
        check(
            completed["status"] == "ready", f"In-app backup did not publish an encrypted download: {reason}"
        )
        check(rejected_write, "The rehearsal did not observe write rejection during read-only capture")
        point_id = completed["id"]
        check(backup_restore.matches(backup_restore.ID, point_id), "Capture returned an invalid snapshot ID")
        ciphertext = self.scratch / "point.tar.gz.age"
        request = urllib.request.Request(  # noqa: S310 - generated loopback address; no redirects or proxies
            self.base + BACKUPS + f"/jobs/{point_id}/download",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        with self.opener.open(request, timeout=180) as response, ciphertext.open("xb") as output:
            shutil.copyfileobj(response, output, length=1024 * 1024)
        check(ciphertext.stat().st_size == completed["bytes"], "Encrypted download was incomplete")
        plaintext = self.scratch / "point.tar.gz"
        backup_restore.command(
            "/usr/bin/age", "-d", "-i", str(self.identity), "-o", str(plaintext), str(ciphertext)
        )
        point = self.snapshots / point_id
        point.mkdir(mode=0o700)
        # Only our own captured, authenticated fixture is unpacked here, never an
        # archive supplied by a third party. Preserve metadata for tree-v1.
        backup_restore.command(
            "/usr/bin/tar",
            "-xzf",
            str(plaintext),
            "--directory",
            str(point),
            "--numeric-owner",
            "--same-owner",
            "--same-permissions",
            "--acls",
            "--xattrs",
            "--xattrs-include=*",
        )
        plaintext.unlink()
        point.chmod(0o700)
        return point, point_id

    def rehearse_in_ui_restore(self, point_id: str, chat: str, run: str) -> None:
        """Restore a physical backup whose PostgreSQL verifier differs from the destination's."""
        secret_key = self.identity.read_text(encoding="utf-8")
        # Mutate live state after capture so we prove in-UI restore actually reverts it.
        extra_chat = self.api("/api/chats", "POST", {"title": "Post-backup chat that should disappear"})["id"]
        check(bool(extra_chat), "Could not create post-backup probe chat")

        # Simulate another install: same role, different database password.
        # The URL-safe fixture password contains no SQL delimiters; send it over stdin.
        destination_password = secrets.token_urlsafe(36)
        self.compose(
            "exec",
            "-T",
            "postgres",
            "psql",
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "temporal",
            "-d",
            "temporal",
            stdin=f"ALTER ROLE temporal PASSWORD '{destination_password}';\n",
        )
        self.values["POSTGRES_PASSWORD"] = destination_password
        self.write_env()
        self.wait_compose("restart with destination PostgreSQL credentials", "postgres", "temporal")

        self.api("/api/auth/reauth", "POST", {"password": self.password})
        preview = self.api(
            BACKUPS + "/restore/verify",
            "POST",
            {"backup_id": point_id, "secret_key": secret_key},
        )
        check(preview["id"] == point_id, "In-UI restore verification returned wrong backup ID")

        print("Rehearsal: starting in-UI restore via Compose backup service", flush=True)
        started = self.api(
            BACKUPS + "/restore/apply",
            "POST",
            {
                "backup_id": point_id,
                "secret_key": secret_key,
                "confirmation": "RESTORE",
                "pause_schedules": True,
            },
        )
        check(started["status"] == "applying", "In-UI restore did not enter applying state")

        # Wait for backend to go down (or finish restarting) and come back healthy with status=completed.
        time.sleep(4)
        until("backend readiness after in-UI restore", self.healthy, bool, timeout=480)
        self.login()

        def restore_done():
            data = self.api(BACKUPS)
            return data.get("restore") or {}

        final = until(
            "in-UI restore completion",
            restore_done,
            lambda st: st.get("status") in {"completed", "failed"},
            timeout=300,
        )
        check(
            final.get("status") == "completed",
            f"In-UI restore failed: {final.get('message') or final.get('error')}",
        )
        # Verify the post-backup chat is gone and original seeded chat is back.
        chats = self.api("/api/chats").get("chats", [])
        chat_ids = {c["id"] for c in chats}
        check(chat in chat_ids, "Seeded chat missing after in-UI restore")
        check(extra_chat not in chat_ids, "Post-backup mutation was not reverted by in-UI restore")
        self.run_history(run)
        self.run_workflow()

        def broker_ready() -> bool:
            try:
                self.compose("exec", "-T", "docker-broker", "/broker", "healthcheck", timeout=10)
            except RuntimeError:
                return False
            return True

        until("broker readiness after cross-password restore", broker_ready, bool)
        print(
            "In-UI restore verified with destination credentials, old history and a new workflow", flush=True
        )

    def cleanup_volumes(self) -> None:
        self.compose("down", "--volumes", "--remove-orphans", "--timeout", "60")
        broker_owned = self.docker(
            "volume",
            "ls",
            "--quiet",
            "--filter",
            f"label={backup_restore.DEPLOYMENT}={self.project}-workflows",
        ).splitlines()
        if broker_owned:
            self.docker("volume", "rm", *broker_owned)

    def git(self, *args: str) -> str:
        return self.compose("exec", "-T", "backend", "git", "-C", "/projects/rehearsal-project", *args)

    def seed_project(self) -> str:
        self.compose("exec", "-T", "backend", "git", "init", "--quiet", "/projects/rehearsal-project")
        self.compose(
            "exec",
            "-T",
            "backend",
            "python",
            "-c",
            "from pathlib import Path; Path('/projects/rehearsal-project/fixture').write_text('project')",
        )
        self.git("add", "fixture")
        self.git(
            "-c", "user.name=Backup Drill", "-c", "user.email=drill@example.invalid", "commit", "-m", "Seed"
        )
        self.git("worktree", "add", "--detach", "/projects/rehearsal-worktree")
        return self.git("rev-parse", "HEAD")

    def rehearse(self) -> None:
        self.compose(
            "--profile",
            "maintenance",
            "build",
            "--with-dependencies",
            *SERVICES,
            "temporal-schema",
            capture=False,
            timeout=3000,
        )
        self.wait_compose("PostgreSQL initialization", "postgres")
        print("Rehearsal: initialize empty Temporal schema", flush=True)
        self.compose("--profile", "maintenance", "run", "--rm", "temporal-schema", "initialize-empty")
        self.wait_compose("Temporal server startup", "temporal")
        self.compose(
            "exec",
            "-T",
            "temporal",
            "temporal",
            "operator",
            "namespace",
            "create",
            "--namespace",
            "default",
            "--retention",
            "7d",
        )
        self.up()
        self.login(initialize=True)
        self.compose("exec", "-T", "backend", "python", "-c", GATEWAY, "seed")
        chat = self.api("/api/chats", "POST", {"title": TITLE})["id"]
        output = json.loads(
            self.compose(
                "exec",
                "-T",
                "backend",
                "python",
                "-c",
                SEED,
                chat,
                MESSAGE,
                ANSWER,
                OUTPUT.hex(),
                ARTIFACT.hex(),
                NATIVE,
            )
        )
        deploy = self.api("/api/workflows/backup_rehearsal/deploy", "POST", {"code": WORKFLOW})
        check(deploy.get("ready"), "Rehearsal workflow could not deploy")
        run = self.run_workflow()
        self.api(
            "/api/workflows/backup_rehearsal/schedule",
            "POST",
            {"frequency": "hourly", "minute": (time.gmtime().tm_min + 30) % 60, "timezone": "UTC"},
        )
        commit = self.seed_project()
        dynamic = self.create_dynamic()
        snapshot, point_id = self.capture()
        workflow = self.api("/api/workflows/backup_rehearsal")
        check(not workflow["schedule"]["paused"], "Capture did not resume the source schedule")
        source_password = self.values["POSTGRES_PASSWORD"]
        self.rehearse_in_ui_restore(point_id, chat, run)
        manifest = backup_restore.verify(snapshot)
        check(set(manifest["dynamic"]) == set(dynamic), "Broker volumes not captured")
        image = f"{self.project}/postgres:dev"
        live = backup_restore.inventory_volumes()
        live_paths = {
            name: Path(live[name]["Mountpoint"]) for name in backup_restore.requested_volumes(manifest)
        }
        try:
            backup_restore.assert_offline(manifest, live_paths)
        except backup_restore.Rejected as exc:
            check("still have containers" in str(exc), "Live restore guard rejected an unexpected condition")
        else:
            raise RuntimeError("Live restore guard did not detect the original deployment")
        print("In-app capture succeeded; removing only the disposable deployment and its volumes", flush=True)
        self.cleanup_volumes()
        # Offline recovery does not reconcile credentials.
        self.values["POSTGRES_PASSWORD"] = source_password
        self.write_env()
        live = backup_restore.inventory_volumes()
        check(
            not live.keys() & backup_restore.requested_volumes(manifest).keys(),
            "Restore would reuse original volumes",
        )
        backup_restore.restore(
            snapshot,
            project=self.project,
            environment=self.environment,
            release=self.release,
            postgres_image=image,
            confirmed=snapshot.name,
        )
        self.up()
        self.login()
        self.compose("exec", "-T", "backend", "python", "-c", GATEWAY, "verify")
        conversation = self.api(f"/api/chats/{chat}")
        check(
            {MESSAGE, ANSWER} <= {entry["content"] for entry in conversation["messages"]},
            "Chat messages did not survive",
        )
        entries = self.api(f"/api/chats/{chat}/session/entries")["entries"]
        check(
            any(entry.get("message", {}).get("content") == NATIVE for entry in entries),
            "Native session did not survive",
        )
        path = f"/api/chats/{chat}/outputs/{output['output']}/revisions/1/files/{output['file']}"
        check(self.api(path, binary=True) == OUTPUT, "Historic MaxIO revision is missing or damaged")
        self.run_history(run)
        workflow = self.api("/api/workflows/backup_rehearsal")
        check(workflow["schedule"]["paused"], "Restored schedule was not held for operator review")
        self.run_workflow()
        check(self.git("rev-parse", "HEAD") == commit, "Project history did not survive")
        worktree = self.compose(
            "exec", "-T", "backend", "git", "-C", "/projects/rehearsal-worktree", "rev-parse", "HEAD"
        )
        check(worktree == commit, "Linked project worktree did not survive")
        artifacts = self.compose(
            "exec",
            "-T",
            "backend",
            "python",
            "-c",
            "from pathlib import Path; print(Path('/artifacts/rehearsal.bin').read_bytes().hex())",
        )
        check(bytes.fromhex(artifacts) == ARTIFACT, "Workflow artifacts did not survive")
        self.compose(
            "exec",
            "-T",
            "backend",
            "python",
            "-c",
            "from pathlib import Path; from nautionette_backend.pi_package_secrets import unseal; "
            "assert unseal(Path('/data/rehearsal.encrypted').read_text()) == {'value': 'fixture-only'}",
        )
        rows = backup_restore.inventory_volumes()
        for name in dynamic:
            check(rows[name]["Labels"] == manifest["dynamic"][name], "Broker volume labels did not survive")
            path = Path(rows[name]["Mountpoint"])
            check(
                backup_restore.fingerprint(path) == manifest["datasets"][name],
                "Broker volume tree did not survive",
            )
        print(
            "Restored sign-in, chat, native session, historic binary, workflow code and old/new runs, "
            "artifacts, project history, encrypted settings, gateway data, and labeled volumes"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable-host", action="store_true", required=True)
    parser.add_argument("--port", type=int, default=18180)
    args = parser.parse_args()
    check(os.geteuid() == 0, "Run as root on a dedicated disposable Linux Docker host")
    check(1024 <= args.port <= 65535, "Choose a valid non-privileged loopback port")
    check(shutil.which("rsync", path="/usr/bin"), "Install /usr/bin/rsync before running the rehearsal")
    backup_restore.docker("info", "--format", "{{.OSType}}")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="denkzeug-backup-drill-", dir="/var/lib") as tmp:
        drill = Drill(Path(tmp), args.port)
        try:
            drill.rehearse()
        finally:
            drill.cleanup_volumes()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(f"Backup rehearsal failed: {exc}", file=sys.stderr)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            # Make failures visible through Checks even without log access.
            message = str(exc).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::error title=Backup rehearsal failed::{message}", flush=True)
        raise SystemExit(1) from None

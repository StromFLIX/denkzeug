"""GitHub Actions -> Coolify, pinning the tested commit. No chat notifications.

Requires the deployment configuration in docs/github-pipelines.md.
Automatic non-release events, prereleases and successful duplicate deliveries are silent.
Manual production retries require a published stable release and the same staging gate.
Never retry a deployment POST blindly: its response may have been lost.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

STABLE_TAG = re.compile(r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)")
SHA = re.compile(r"[0-9a-f]{40}")
MANUAL_STAGING_RUN_TITLE = "Deploy staging (manual)"


def candidate(event_name: str, event: dict, repository: str) -> tuple[str, str] | None:
    if event.get("repository", {}).get("full_name") != repository:
        raise ValueError("Event repository does not match this repository")
    if event_name == "workflow_dispatch":
        if event.get("ref") not in {"main", "refs/heads/main"}:
            raise ValueError("Run the manual release pipeline from main")
        inputs = event.get("inputs") or {}
        raw_target = inputs.get("target")
        target_choice = "production" if raw_target in {None, ""} else raw_target
        if target_choice not in {"production", "staging"}:
            raise ValueError("Manual deployment target must be production or staging")
        if target_choice == "staging":
            if str(inputs.get("release_tag") or "").strip():
                raise ValueError("Manual staging deployment must not specify release_tag")
            commit = subprocess.check_output(  # noqa: S603 - fixed git arguments; no shell
                ["/usr/bin/git", "rev-parse", "--verify", "refs/remotes/origin/main^{commit}"],
                text=True,
            ).strip()
            if not SHA.fullmatch(commit):
                raise ValueError("Expected a full commit SHA")
            if not ci_verified(repository, commit):
                raise ValueError(
                    "Manual staging deployment requires a successful CI run on main for this exact commit"
                )
            return "staging", commit
    if event_name in {"release", "workflow_dispatch"}:
        release = (
            manual_release(event, repository)
            if event_name == "workflow_dispatch"
            else event.get("release", {})
        )
        tag = release.get("tag_name", "")
        if (
            (event_name == "release" and event.get("action") != "published")
            or release.get("draft") is not False
            or release.get("prerelease") is not False
            or not STABLE_TAG.fullmatch(tag)
        ):
            return None
        # Resolve annotated/lightweight tags to a commit, never target_commitish
        # (which can simply be a moving branch name).
        commit = subprocess.check_output(  # noqa: S603 - tag strictly validated above; no shell
            ["/usr/bin/git", "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}"],
            text=True,
        ).strip()
        if event_name == "workflow_dispatch":
            # Dispatch SHA identifies main, not the requested tag. Compare the
            # fetched tag with GitHub instead; never use main as the release pin.
            remote = request(
                f"https://api.github.com/repos/{repository}/commits/{tag}", required("GITHUB_TOKEN")
            )
            if not isinstance(remote, dict) or remote.get("sha") != commit:
                raise ValueError("Release tag moved during manual verification; refusing to deploy")
        target = "production"
    elif event_name == "workflow_run":
        run = event.get("workflow_run", {})
        if (
            event.get("action") != "completed"
            or run.get("conclusion") != "success"
            or run.get("event") not in {"push", "workflow_dispatch"}
            or run.get("head_branch") != "main"
            or run.get("head_repository", {}).get("full_name") != repository
        ):
            return None
        commit, target = run.get("head_sha", ""), "staging"
    else:
        return None
    if not SHA.fullmatch(commit):
        raise ValueError("Expected a full commit SHA")
    return target, commit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward service credentials to a redirect destination.
        return None


def https_url(value: str) -> str:
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("Configure a direct HTTPS URL without credentials/query/fragment")
    return value.rstrip("/")


def request(
    url: str, token: str, method: str = "GET", payload: dict | None = None, *, internal: bool = False
):
    if urlsplit(url).scheme != "https":
        raise ValueError("Only HTTPS is permitted")
    req = urllib.request.Request(  # noqa: S310 - HTTPS only, redirects disabled
        url,
        method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={
            **({"X-Internal-Token": token} if internal else {"Authorization": f"Bearer {token}"}),
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        # Coolify bodies can contain logs/configuration. Never echo them.
        raise RuntimeError(f"Deployment API returned HTTP {exc.code}") from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        # Coolify/PHP fatal errors (e.g. memory_limit exhaustion) append plain-text
        # diagnostics whose JSONDecodeError.doc carries raw response bytes; redact it.
        raise RuntimeError("Deployment API returned invalid JSON") from None
    except urllib.error.URLError:
        raise RuntimeError("Deployment API unreachable; inspect before retrying a deployment") from None


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Configure {name} in GitHub Actions first")
    return value


def manual_release(event: dict, repository: str) -> dict:
    if event.get("ref") not in {"main", "refs/heads/main"}:
        raise ValueError("Run the manual release pipeline from main")
    tag = event.get("inputs", {}).get("release_tag", "")
    if not isinstance(tag, str) or not STABLE_TAG.fullmatch(tag):
        raise ValueError("release_tag must be a stable vX.Y.Z tag")
    release = request(
        f"https://api.github.com/repos/{repository}/releases/tags/{tag}", required("GITHUB_TOKEN")
    )
    if (
        not isinstance(release, dict)
        or release.get("tag_name") != tag
        or release.get("draft") is not False
        or release.get("prerelease") is not False
        or not release.get("published_at")
    ):
        raise ValueError("Manual promotion requires an existing published stable release")
    return release


def identifier(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", value):
        raise ValueError("Invalid Coolify resource identifier")
    return value


class Coolify:
    def __init__(self):
        self.url = https_url(required("COOLIFY_URL")) + "/api/v1"
        self.token = required("COOLIFY_TOKEN")

    def call(self, path: str, method: str = "GET", payload: dict | None = None):
        return request(self.url + path, self.token, method, payload)

    def history(self, app: str, *, page_size: int = 10) -> list[dict]:
        # Tokens with read:sensitive cause Coolify to serialize full build logs into
        # /deployments/applications/{uuid}, which can exceed PHP's 128 MiB memory_limit
        # on large pages (e.g. take=100). Page conservatively and stop once we have
        # non-preview history.
        skip = 0
        while True:
            result = self.call(f"/deployments/applications/{app}?skip={skip}&take={page_size}")
            batch = result["deployments"]
            # PR previews must never qualify as the staging/main deployment.
            rows = [row for row in batch if not row.get("pull_request_id")]
            if rows or len(batch) < page_size:
                return rows
            skip += len(batch)

    def has_active_deployment(self, app: str) -> bool:
        # /deployments returns every queued/in_progress deployment with sensitive data
        # stripped; check it directly instead of scanning all historical build logs.
        active = self.call("/deployments")
        if not isinstance(active, list):
            raise RuntimeError("Unexpected active deployments response from Coolify")
        return any(
            isinstance(row, dict)
            and (
                row.get("application_uuid") == app
                or str(row.get("deployment_url") or "").find(f"/application/{app}/") != -1
            )
            and row.get("status") in {"queued", "in_progress"}
            for row in active
        )

    def deployed(self, app: str, commit: str) -> bool:
        details = self.call(f"/applications/{app}")
        history = self.history(app)
        return bool(
            details.get("git_commit_sha") == commit
            and str(details.get("status", "")).startswith("running")
            and history
            and history[0].get("status") == "finished"
            and history[0].get("commit") == commit
        )


def ensure_output_storage_credentials(api: Coolify, app: str) -> None:
    """Provision independent MaxIO credentials once, without logging or rotating them."""
    path = f"/applications/{app}/envs"
    existing = {
        row["key"]: row.get("value")
        for row in api.call(path)
        if row.get("key") in {"MAXIO_ACCESS_KEY", "MAXIO_SECRET_KEY"} and not row.get("is_preview", False)
    }
    missing = [
        key for key in ("MAXIO_ACCESS_KEY", "MAXIO_SECRET_KEY") if not str(existing.get(key) or "").strip()
    ]
    if not missing:
        return
    generated = {key: secrets.token_hex(32 if key == "MAXIO_SECRET_KEY" else 16) for key in missing}
    api.call(
        path + "/bulk",
        "PATCH",
        {
            "data": [
                {
                    "key": key,
                    "value": value,
                    "is_buildtime": True,
                    "is_runtime": True,
                    "is_literal": True,
                }
                for key, value in generated.items()
            ]
        },
    )
    verified = {
        row["key"]: row.get("value")
        for row in api.call(path)
        if row.get("key") in generated and not row.get("is_preview", False)
    }
    if any(verified.get(key) != value for key, value in generated.items()):
        raise RuntimeError("Coolify did not persist the output storage credentials; nothing was deployed")


def healthy(target: str) -> None:
    url = https_url(required("APP_URL"))
    try:
        state = request(url + "/internal/system", required("INTERNAL_TOKEN"), internal=True)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RuntimeError("Health endpoint returned invalid JSON") from None
    except TimeoutError:
        raise RuntimeError("Health endpoint request timed out") from None
    if not isinstance(state, dict):
        raise RuntimeError("Health endpoint returned a non-object response")

    # Only log fixed field names and allowlisted values. Component detail and
    # arbitrary response text can contain credentials, URLs or configuration.
    problems = []
    if state.get("environment") != target:
        problems.append("environment does not match deployment target")
    if state.get("auth_enabled") is not True:
        problems.append("auth_enabled is not true")
    # The controller on main can also deploy releases from before SQLite versioning.
    if "sqlite_schema" in state:
        schema = state["sqlite_schema"]
        if (
            not isinstance(schema, dict)
            or type(schema.get("current")) is not int
            or type(schema.get("target")) is not int
            or schema["current"] < 1
            or schema["current"] != schema["target"]
        ):
            problems.append("backend SQLite revision does not match its target")
        else:
            print(f"Backend SQLite revision {schema['current']} verified.", flush=True)
    expected = {"temporal", "broker", "agentgateway", "workflow-mcp"}
    components = state.get("components")
    if not isinstance(components, list) or any(not isinstance(item, dict) for item in components):
        problems.append("components is not a list of objects")
    else:
        if any(item.get("name") not in tuple(expected) for item in components):
            problems.append("unexpected component name")
        for name in sorted(expected):
            matches = [item for item in components if item.get("name") == name]
            if not matches:
                problems.append(f"{name}: missing")
            elif len(matches) != 1:
                problems.append(f"{name}: duplicate entries")
            elif matches[0].get("status") != "ok":
                status = matches[0].get("status")
                label = status if status in ("down", "degraded") else "missing or unrecognized status"
                problems.append(f"{name}: {label}")
    expected_broker = os.environ.get("EXPECTED_BROKER_IMPLEMENTATION", "").strip()
    if expected_broker:
        if expected_broker not in {"rust", "python"}:
            raise ValueError("Invalid EXPECTED_BROKER_IMPLEMENTATION")
        matches = [
            item
            for item in (components if isinstance(components, list) else [])
            if isinstance(item, dict) and item.get("name") == "broker"
        ]
        if len(matches) != 1 or not isinstance(matches[0].get("detail"), dict):
            problems.append("broker implementation identity is missing")
        elif matches[0]["detail"].get("implementation") != expected_broker:
            problems.append("broker implementation does not match staging candidate")
    if problems:
        raise RuntimeError("Health checks failed: " + "; ".join(problems))
    try:
        storage = request(url + "/internal/settings/storage", required("INTERNAL_TOKEN"), internal=True)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RuntimeError("Output storage health endpoint returned invalid JSON") from None
    except TimeoutError:
        raise RuntimeError("Output storage health endpoint request timed out") from None
    if (
        not isinstance(storage, dict)
        or not isinstance(storage.get("health"), dict)
        or storage["health"].get("status") != "ok"
    ):
        # Never echo provider diagnostics, transfer URLs or credentials.
        raise RuntimeError("Output storage health check failed; inspect Settings → Storage")


def health_timeout() -> int:
    value = os.environ.get("DEPLOY_HEALTH_TIMEOUT_SECONDS", "").strip() or "600"
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 1800:
        raise ValueError("DEPLOY_HEALTH_TIMEOUT_SECONDS must be an integer between 1 and 1800")
    return int(value)


def wait_for_health(target: str, timeout: int) -> None:
    started = time.monotonic()
    deadline = started + timeout
    attempt = 0
    while True:
        attempt += 1
        try:
            healthy(target)
            return
        except RuntimeError as exc:
            now = time.monotonic()
            print(
                f"Health verification ({target}), attempt {attempt}, {now - started:.0f}s elapsed: {exc}",
                flush=True,
            )
            if now >= deadline:
                raise RuntimeError(
                    f"Post-deployment health verification timed out after {now - started:.0f}s "
                    f"(budget {timeout}s). Last check: {exc}"
                ) from None
            time.sleep(min(10, deadline - now))


def wait_for_coolify_health(api: Coolify, app: str, commit: str, timeout: int) -> None:
    started = time.monotonic()
    deadline = started + timeout
    attempt = 0
    while True:
        attempt += 1
        details = api.call(f"/applications/{app}")
        if details.get("git_commit_sha") != commit:
            raise RuntimeError("Coolify application revision changed during health verification")
        status = details.get("status")
        if status == "running:healthy":
            return
        now = time.monotonic()
        safe_status = (
            status
            if status
            in {
                "degraded:unhealthy",
                "exited",
                "paused:unknown",
                "restarting:unknown",
                "running:unknown",
                "running:unhealthy",
                "starting:unknown",
            }
            else "missing or unrecognized status"
        )
        print(
            f"Coolify health verification, attempt {attempt}, {now - started:.0f}s elapsed: {safe_status}",
            flush=True,
        )
        if now >= deadline:
            raise RuntimeError(
                f"Coolify did not report running:healthy after {now - started:.0f}s "
                f"(budget {timeout}s). Last status: {safe_status}"
            )
        time.sleep(min(10, deadline - now))


def ci_verified(repository: str, commit: str) -> bool:
    """Manual staging dispatches still require a passing CI run on main for the exact commit."""
    base = f"https://api.github.com/repos/{repository}"
    runs = request(
        f"{base}/actions/workflows/ci.yml/runs?head_sha={commit}&branch=main&per_page=20",
        required("GITHUB_TOKEN"),
    ).get("workflow_runs", [])
    for run in runs:
        if (
            run.get("head_sha") != commit
            or run.get("head_branch") != "main"
            or run.get("event") not in {"push", "workflow_dispatch"}
            or (run.get("head_repository") or {}).get("full_name") != repository
            or run.get("conclusion") == "skipped"
        ):
            continue
        return run.get("status") == "completed" and run.get("conclusion") == "success"
    return False


def staging_verified(repository: str, commit: str) -> bool:
    """A finished Coolify deployment alone is not proof its smoke tests passed."""
    base = f"https://api.github.com/repos/{repository}"
    runs = request(
        f"{base}/actions/workflows/deploy.yml/runs?head_sha={commit}&per_page=20",
        required("GITHUB_TOKEN"),
    ).get("workflow_runs", [])
    required_steps = {
        "Pin, deploy, and verify",
        "Verify workflow disable and result delivery (staging only)",
        "Creative-app artifact readiness diagnostics (staging only)",
    }
    for run in runs:
        event = run.get("event")
        is_staging_run = event == "workflow_run" or (
            event == "workflow_dispatch" and run.get("display_title") == MANUAL_STAGING_RUN_TITLE
        )
        if (
            not is_staging_run
            or run.get("head_sha") != commit
            or run.get("head_branch") != "main"
            or (run.get("head_repository") or {}).get("full_name") != repository
            or run.get("conclusion") == "skipped"
        ):
            continue
        # A newer failed/in-progress verification supersedes an older success.
        if (
            run.get("status") != "completed"
            or run.get("conclusion") != "success"
            or type(run.get("id")) is not int
        ):
            return False
        jobs = request(f"{base}/actions/runs/{run['id']}/jobs?per_page=100", required("GITHUB_TOKEN")).get(
            "jobs", []
        )
        return any(
            job.get("name") == "deploy"
            and job.get("conclusion") == "success"
            and required_steps
            <= {step.get("name") for step in job.get("steps", []) if step.get("conclusion") == "success"}
            for job in jobs
        )
    return False


def build_metadata_matches(api: Coolify, app: str, commit: str, release_tag: str) -> bool:
    rows = api.call(f"/applications/{app}/envs")
    values = {row.get("key"): row.get("value") for row in rows if not row.get("is_preview", False)}
    return values.get("APP_VERSION") == commit and (values.get("APP_RELEASE_TAG") or "") == release_tag


def temporal_maintenance(api: Coolify, app: str, target: str, commit: str):
    from scripts.temporal_deploy import TemporalDeployment

    return TemporalDeployment(api, app, target, commit)


def preserve_temporal_shards(api: Coolify, app: str, shards: str) -> None:
    if not isinstance(shards, str) or not shards.isdecimal() or int(shards) < 1:
        raise ValueError("Invalid Temporal history shard count")
    path = f"/applications/{app}/envs"
    values = {row.get("key"): row.get("value") for row in api.call(path) if not row.get("is_preview", False)}
    if values.get("TEMPORAL_NUM_HISTORY_SHARDS") != shards:
        api.call(
            path + "/bulk",
            "PATCH",
            {
                "data": [
                    {
                        "key": "TEMPORAL_NUM_HISTORY_SHARDS",
                        "value": shards,
                        "is_buildtime": True,
                        "is_runtime": True,
                        "is_literal": True,
                    }
                ]
            },
        )
        rows = api.call(path)
        if not any(
            row.get("key") == "TEMPORAL_NUM_HISTORY_SHARDS"
            and row.get("value") == shards
            and not row.get("is_preview", False)
            for row in rows
        ):
            raise RuntimeError("Coolify did not persist the existing Temporal shard count")


def verify_coolify_revision_running(api: Coolify, app: str, commit: str) -> None:
    details = api.call(f"/applications/{app}")
    if details.get("git_commit_sha") != commit:
        raise RuntimeError("Coolify application revision changed during health verification")
    status = str(details.get("status") or "")
    if status in {"exited", "restarting:unknown", "paused:unknown"}:
        raise RuntimeError(f"Coolify reported unhealthy container state: {status}")


def deploy(target: str, commit: str, release_tag: str = "") -> str | None:
    # Metadata describes this deployment's intent, not any tag on the source.
    if release_tag and (
        target != "production" or len(release_tag) > 64 or not STABLE_TAG.fullmatch(release_tag)
    ):
        raise ValueError("Release metadata requires a production stable vX.Y.Z tag")
    api = Coolify()
    app = identifier(required("COOLIFY_APPLICATION_UUID"))
    # Preflight health configuration before making changes.
    https_url(required("APP_URL"))
    required("INTERNAL_TOKEN")
    timeout = health_timeout()
    if api.deployed(app, commit) and build_metadata_matches(api, app, commit, release_tag):
        maintenance = temporal_maintenance(api, app, target, commit)
        maintenance.prepare()
        if target == "production":
            wait_for_coolify_health(api, app, commit, timeout)
        else:
            verify_coolify_revision_running(api, app, commit)
        wait_for_health(target, timeout)
        maintenance.finish()
        return None
    staging = identifier(required("COOLIFY_STAGING_APPLICATION_UUID")) if target == "production" else app
    for guarded in {app, staging}:
        description = str(api.call(f"/applications/{guarded}").get("description") or "")
        if description.startswith("[nautionette-refresh:") or (
            guarded != app and description.startswith("[nautionette-temporal:")
        ):
            raise RuntimeError(
                "Staging refresh/Temporal maintenance guard is active; finish/recover it first"
            )
    if target == "production":
        if staging == app or not api.deployed(staging, commit):
            raise RuntimeError("Release must be the exact commit currently deployed successfully in staging")
        if not staging_verified(required("GITHUB_REPOSITORY"), commit):
            raise RuntimeError(
                "Production promotion requires successful staging health "
                "and creative-app checks for this exact commit"
            )
    if api.has_active_deployment(app) or any(
        row.get("status") in {"queued", "in_progress"} for row in api.history(app)
    ):
        raise RuntimeError("Another deployment is active; refusing to change its commit")
    details = api.call(f"/applications/{app}")
    if details.get("git_branch") != "main" or details.get("build_pack") != "dockercompose":
        raise RuntimeError("Expected the main-branch Docker Compose application")
    if details.get("git_repository", "").removesuffix(".git").removeprefix("https://github.com/") != required(
        "GITHUB_REPOSITORY"
    ):
        raise RuntimeError("Coolify application uses a different repository")
    # All source/release/staging gates have passed. Migration is durable and
    # finishes before any new application/server container can be deployed.
    maintenance = temporal_maintenance(api, app, target, commit)
    shards = maintenance.prepare()
    preserve_temporal_shards(api, app, shards)
    api.call(
        f"/applications/{app}",
        "PATCH",
        {
            "git_commit_sha": commit,
            "is_auto_deploy_enabled": False,
        },
    )
    if api.call(f"/applications/{app}").get("git_commit_sha") != commit:
        raise RuntimeError("Coolify did not accept the commit pin; nothing was deployed")
    # Resource labels must identify the actual tested source, not a stale manual version.
    # Keep is_buildtime=False so Coolify does not inject APP_VERSION into every stage of
    # every Compose Dockerfile and bust layer caches across all 16 services on each commit.
    # frontend-web still receives both explicitly via docker-compose.yaml build.args.
    api.call(
        f"/applications/{app}/envs/bulk",
        "PATCH",
        {
            "data": [
                {
                    "key": "APP_VERSION",
                    "value": commit,
                    "is_buildtime": False,
                    "is_runtime": True,
                    "is_literal": True,
                },
                {
                    "key": "APP_RELEASE_TAG",
                    "value": release_tag,
                    "is_buildtime": False,
                    "is_runtime": True,
                    "is_literal": True,
                },
            ]
        },
    )
    versions = api.call(f"/applications/{app}/envs")
    if not any(
        row.get("key") == "APP_VERSION" and row.get("value") == commit and not row.get("is_preview", False)
        for row in versions
    ):
        raise RuntimeError("Coolify did not accept the source version; nothing was deployed")
    if not any(
        row.get("key") == "APP_RELEASE_TAG"
        and (row.get("value") or "") == release_tag
        and not row.get("is_preview", False)
        for row in versions
    ):
        raise RuntimeError("Coolify did not accept the release metadata; nothing was deployed")
    ensure_output_storage_credentials(api, app)
    queued = api.call("/deploy", "POST", {"uuid": app, "force": False})
    deployments = queued.get("deployments", [])
    if len(deployments) != 1 or deployments[0].get("resource_uuid") != app:
        raise RuntimeError("Unexpected deployment acknowledgement; inspect Coolify before retrying")
    deployment = identifier(deployments[0].get("deployment_uuid", ""))
    # The detached pre-hook may include a large verified backup/restore.
    deadline = time.monotonic() + 7200
    while time.monotonic() < deadline:
        state = api.call(f"/deployments/{deployment}")
        status = state.get("status")
        if status == "finished":
            if state.get("commit") != commit:
                raise RuntimeError("Coolify deployed a different commit! Inspect production immediately")
            break
        if status not in {"queued", "in_progress"}:
            raise RuntimeError("Coolify deployment unsuccessful; inspect its deployment history")
        time.sleep(3)
    else:
        raise RuntimeError("Deployment timed out; it may still be active in Coolify")
    # Worker images can still be initializing after Compose reports finished.
    print(
        f"Coolify deployment {deployment} finished; verifying {target} health (budget {timeout}s).",
        flush=True,
    )
    if target == "production":
        wait_for_coolify_health(api, app, commit, timeout)
    else:
        verify_coolify_revision_running(api, app, commit)
    wait_for_health(target, timeout)
    maintenance.finish()
    return deployment


def main() -> None:
    event = json.loads(Path(required("GITHUB_EVENT_PATH")).read_text())
    event_name = required("GITHUB_EVENT_NAME")
    if event_name == "workflow_dispatch" and required("GITHUB_REF") != "refs/heads/main":
        raise ValueError("Run the manual release pipeline from main")
    selection = candidate(event_name, event, required("GITHUB_REPOSITORY"))
    if selection is None:
        return
    target, commit = selection
    if target == "production" and event_name == "release" and commit != required("GITHUB_SHA"):
        raise ValueError("Release tag moved since the event; refusing to deploy")
    if target == "staging":
        current = subprocess.check_output(
            ["/usr/bin/git", "rev-parse", "refs/remotes/origin/main"],
            text=True,
        ).strip()
        if commit != current:
            return  # A late CI result must not roll staging back.
    # candidate() has already verified the published release and resolved its
    # exact commit. Staging must always clear any previous release label.
    release_tag = (
        event["inputs"]["release_tag"]
        if target == "production" and event_name == "workflow_dispatch"
        else event["release"]["tag_name"]
        if target == "production"
        else ""
    )
    deployment = deploy(target, commit, release_tag)
    if deployment:
        print(f"Deployed {commit} to {target}; deployment {deployment}; health checks passed.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"Deployment failed: {exc}", file=sys.stderr)
        sys.exit(1)

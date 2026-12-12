"""Verify the self-hosted installer and one-time pairing with the staging QA account."""

from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener
from uuid import uuid4

from scripts.account_session import AccountSession, NoRedirect

BASE = "/api/cli/v1/device"


class MissingSearchTool(RuntimeError):
    pass


def pairing_origin(deploy_origin: str) -> str:
    if not re.fullmatch(r"https://[a-zA-Z0-9][a-zA-Z0-9.-]*(?::[0-9]+)?", deploy_origin):
        raise RuntimeError("Configure a valid HTTPS staging APP_URL")
    # The existing deployment check may use the legacy ingress alias. Never
    # derive the sign-in destination from bytes returned by an installer.
    if deploy_origin == "https://app.nautionette.stage.stromflix.com":
        brand = Path(__file__).resolve().parents[1] / "branding" / "brand.json"
        return str(json.loads(brand.read_text(encoding="utf-8"))["stagingApp"])
    return deploy_origin


def check(deploy_origin: str) -> None:
    base = pairing_origin(deploy_origin)
    public = build_opener(NoRedirect())

    def get(path: str, origin: str = base) -> bytes:
        with public.open(Request(origin + path), timeout=20) as response:  # noqa: S310 - fixed paths at validated origin
            body = response.read(128_001)
            if len(body) > 128_000:
                raise RuntimeError("Unexpected CLI verification response size")
            return body

    health = json.loads(get("/healthz"))
    if health.get("environment") != "staging":
        raise RuntimeError("CLI pairing smoke must use the dedicated staging account and instance")
    if deploy_origin != base:
        deployed = json.loads(get("/healthz", deploy_origin))
        if not health.get("build_commit") or any(
            health.get(field) != deployed.get(field) for field in ("environment", "build_commit")
        ):
            raise RuntimeError("The canonical staging app and deployment alias serve different builds")
    for script in ("install.sh", "install.ps1"):
        body = get(f"/{script}")
        binding = re.search(rb"Buffer\.from\('([A-Za-z0-9+/=]+)', 'base64'\)\.toString\('utf8'\)", body)
        if not binding or base64.b64decode(binding[1]).decode() != base or b"@@INSTANCE_ORIGIN@@" in body:
            raise RuntimeError(f"{script} did not pin the staging instance origin")

    def post(path: str, payload: dict, session: AccountSession | None = None) -> dict:
        request = Request(  # noqa: S310 - fixed API paths at validated origin
            base + BASE + path,
            method="POST",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        opener = session or public
        with opener.open(request, timeout=20) as response:  # noqa: S310
            return json.load(response)

    print("Self-hosted CLI installers verified at the canonical staging app.", flush=True)
    name = f"Staging CLI smoke {uuid4().hex}"
    with AccountSession.from_env(base) as session:
        device = post("/start", {"name": name})
        user_code = {"user_code": device["user_code"]}
        claim = {"device_code": device["device_code"]}
        try:
            review = post("/review", user_code, session)
            if review["name"] != name or {item["scope"] for item in review["permissions"]} != {
                "cli:connect",
                "cli:tools",
            }:
                raise RuntimeError("Device consent did not describe the expected permissions")
            available = {item["name"] for item in review["tools"]}
            # Staging has Brave Search configured. Require its tool to appear and
            # be grantable; pairing without tools does not verify tool discovery.
            selected = sorted(name for name in available if name.endswith("_brave_web_search"))[:1]
            if not selected:
                raise MissingSearchTool
            if post("/decide", {**user_code, "approve": True, "tool_names": selected}, session) != {
                "approved": True
            }:
                raise RuntimeError("CLI device approval failed")
            credential = post("/token", claim)
            if credential["status"] != "approved":
                raise RuntimeError("Approved device could not claim a credential")
            with session.open(Request(base + "/api/tokens"), timeout=20) as response:  # noqa: S310
                issued = next(
                    (item for item in json.load(response)["tokens"] if item["name"] == f"CLI · {name}"), None
                )
            expected = [{"scope": "cli:connect", "resources": None}]
            if selected:
                expected.append({"scope": "cli:tools", "resources": selected})
            if issued is None or issued["grants"] != expected:
                raise RuntimeError("Device key grants did not match the reviewed selection")
            agents = Request(  # noqa: S310 - fixed API path at validated origin
                base + "/api/cli/v1/agents", headers={"Authorization": f"Bearer {credential['key']}"}
            )
            with public.open(agents, timeout=20) as response:  # noqa: S310
                if not isinstance(json.load(response).get("agents"), list):
                    raise RuntimeError("Paired credential could not use the CLI API")
            try:
                post("/token", claim)
            except HTTPError as exc:
                if exc.code != 404:
                    raise
            else:
                raise RuntimeError("Device code could be claimed twice")
        finally:
            with session.open(Request(base + "/api/tokens"), timeout=20) as response:  # noqa: S310
                for item in json.load(response)["tokens"]:
                    if item["name"] == f"CLI · {name}" and item["revoked_at"] is None:
                        if not re.fullmatch(r"key_[0-9a-f]+", item["id"]):
                            raise RuntimeError("Unexpected CLI credential ID")
                        revoke = Request(  # noqa: S310 - validated key ID and origin
                            base + "/api/tokens/" + item["id"], method="DELETE"
                        )
                        with session.open(revoke, timeout=20):
                            pass


if __name__ == "__main__":
    try:
        check(os.environ.get("APP_URL", "").rstrip("/"))
    except MissingSearchTool:
        raise SystemExit("The staging CLI consent list is missing Brave Web Search.") from None
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        # Never log a response body or an exception that can include credentials.
        status = f", HTTP {error.code}" if isinstance(error, HTTPError) else ""
        raise SystemExit(f"CLI pairing staging check failed ({type(error).__name__}{status}).") from None
    print("Self-hosted CLI installers and one-time device pairing verified.")

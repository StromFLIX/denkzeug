"""Verify the served private-Coolify staging build over its public HTTPS ingress."""

from __future__ import annotations

import argparse
import time
from urllib.parse import urlsplit

from scripts import coolify_release as release


def verify() -> None:
    sha = release.required("EXPECTED_SHA")
    if not release.SHA.fullmatch(sha):
        raise ValueError("Verification requires a full candidate SHA")
    app = release.identifier(release.required("REQUEST_STAGING_UUID"))
    release.identifier(release.required("REQUEST_DEPLOYMENT_UUID"))
    if app != release.required("EXPECTED_STAGING_UUID"):
        raise ValueError("Request does not identify the configured private staging app")
    base = release.https_url(release.required("APP_URL"))
    if urlsplit(base).path:
        raise ValueError("APP_URL must be an HTTPS origin")
    # No authentication material is needed for the public identity probe.
    health = release.request(base + "/healthz", "", internal=True)
    if (
        not isinstance(health, dict)
        or health.get("environment") != "staging"
        or health.get("build_commit") != sha
        or health.get("chat_draining") is not False
        or health.get("status") != "ok"
        or health.get("release_tag") not in (None, "")
    ):
        raise RuntimeError("Private staging is not serving the expected ready staging build")
    release.healthy("staging")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wait", action="store_true", help="Allow time for staging to become ready")
    args = parser.parse_args()
    deadline = time.monotonic() + (release.health_timeout() if args.wait else 0)
    while True:
        try:
            verify()
        except RuntimeError as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            print(f"Waiting for private staging readiness: {exc}", flush=True)
            time.sleep(min(10, remaining))
        else:
            print("Verified served private staging SHA and authenticated readiness", flush=True)
            break


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError) as error:
        raise SystemExit(f"Private staging verification failed: {error}") from None

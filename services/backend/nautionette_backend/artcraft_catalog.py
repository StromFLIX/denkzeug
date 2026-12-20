"""Discover official Linux release offers from ArtCraft's signed launcher feed."""

from __future__ import annotations

import base64
import tomllib
from typing import TypedDict

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from nautionette.artcraft import (
    MAX_APPS,
    MAX_ARCHIVE_BYTES,
    app_id,
    architecture,
    asset_name,
    release,
    version,
)

from .clients.http import shared

CATALOG_URL = "https://getartcraft.com/launcher-catalog.toml"
# storytold/craft-launcher: crates/core/assets/launcher-catalog-public-key.pem
_PUBLIC_KEY = base64.b64decode("rvYP9xTYyIXT+nJ3kRzhHtkTqbC1UnDCHPvO8iP/qRs=")


class Offer(TypedDict):
    name: str
    description: str
    release: dict[str, str]


def parse(data: bytes, signature: bytes) -> dict[str, Offer]:
    Ed25519PublicKey.from_public_bytes(_PUBLIC_KEY).verify(
        base64.b64decode(signature.strip(), validate=True), data
    )
    rows = tomllib.loads(data.decode()).get("apps")
    if not isinstance(rows, list) or len(rows) > MAX_APPS:
        raise ValueError("Invalid ArtCraft catalog")
    arch = architecture()
    offers: dict[str, Offer] = {}
    for row in rows:
        try:
            app = app_id(row["id"])
            if (
                row["kind"] != "official"
                or row["publisher"] != "ArtCraft"
                or row["repo"] != f"storytold/{app}"
            ):
                continue
            stable = row["releases"]["stable"]
            selected = version(stable["version"])
            if stable["tag"] != f"v{selected}" or stable["prerelease"] or "-" in selected:
                continue
            assets = {asset["name"]: asset for asset in stable["assets"]}
            for cli in (True, False):
                name = asset_name(app, selected, arch, cli=cli)
                asset = assets.get(name)
                if (
                    not asset
                    or asset["download_url"]
                    != f"https://github.com/storytold/{app}/releases/download/v{selected}/{name}"
                ):
                    continue
                if type(asset["size_bytes"]) is not int or not 0 < asset["size_bytes"] <= MAX_ARCHIVE_BYTES:
                    continue
                spec = release({"app": app, "version": selected, "arch": arch, "sha256": asset["sha256"]})
                offers[app] = {
                    "name": str(row["name"])[:100],
                    "description": str(row["tagline"])[:300],
                    "release": spec,
                }
                break
        except (KeyError, ValueError, TypeError):
            continue
    if not offers:
        raise ValueError("No compatible ArtCraft releases found")
    return offers


async def _read(url: str, limit: int) -> bytes:
    async with shared().stream("GET", url, follow_redirects=False, timeout=15) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > limit:
                raise ValueError("ArtCraft catalog exceeds its size limit")
            body.extend(chunk)
        return bytes(body)


async def discover() -> dict[str, Offer]:
    data = await _read(CATALOG_URL, 1024 * 1024)
    signature = await _read(CATALOG_URL + ".sig", 128)
    return parse(data, signature)

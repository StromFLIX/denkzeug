from __future__ import annotations

import base64

import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from nautionette.artcraft import architecture
from nautionette_backend import artcraft_catalog


def signed_catalog(monkeypatch, data: bytes) -> bytes:
    private = Ed25519PrivateKey.generate()
    monkeypatch.setattr(artcraft_catalog, "_PUBLIC_KEY", private.public_key().public_bytes_raw())
    return base64.b64encode(private.sign(data))


def entry(app: str, *, repo: str | None = None, origin: str = "https://github.com") -> str:
    archive = f"{app}-cli-1.2.3-linux-{architecture()}.tar.gz"
    return f'''[[apps]]
id = "{app}"
name = "{app}"
kind = "official"
publisher = "ArtCraft"
repo = "{repo or f"storytold/{app}"}"
tagline = "A creative app"
[apps.releases.stable]
tag = "v1.2.3"
version = "1.2.3"
prerelease = false
[[apps.releases.stable.assets]]
name = "{archive}"
size_bytes = 312
sha256 = "{"a" * 64}"
download_url = "{origin}/storytold/{app}/releases/download/v1.2.3/{archive}"
'''


async def test_discover_signed_catalog_accepts_new_official_apps_but_not_alternate_repos(http, monkeypatch):
    data = (
        entry("newcraft")
        + entry("wrong-repo", repo="other/wrong-repo")
        + entry("wrong-origin", origin="https://other.example")
    ).encode()
    signature = signed_catalog(monkeypatch, data)
    url = artcraft_catalog.CATALOG_URL
    http[url + ".sig"] = lambda _: httpx.Response(200, content=signature)
    http[url] = lambda _: httpx.Response(200, content=data)
    offers = await artcraft_catalog.discover()
    assert list(offers) == ["newcraft"]
    assert offers["newcraft"]["release"] == {
        "app": "newcraft",
        "version": "1.2.3",
        "arch": architecture(),
        "sha256": "a" * 64,
    }
    with pytest.raises(InvalidSignature):
        artcraft_catalog.parse(data.replace(b"newcraft", b"badcraft"), signature)


async def test_catalog_download_rejects_unbounded_content(http):
    http[artcraft_catalog.CATALOG_URL] = lambda _: httpx.Response(200, content=b"a" * (1024 * 1024 + 1))
    with pytest.raises(ValueError, match="size limit"):
        await artcraft_catalog.discover()

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Static serving of the web admin console (ADR-0067).

The console is a single-page application: these tests check what a browser
receives under the console prefix — assets, the SPA entry point for client-side
routes, the security and cache headers — and that the network gate and the dist
directory confinement hold.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from fastapi import FastAPI
from hsync_common.protocol.rest import WEBUI_PATH_PREFIX
from httpx import ASGITransport, AsyncClient

from hsync_server import webui
from hsync_server.error_handlers import register_exception_handlers

INDEX = b"<!doctype html><div id=root></div>"
ASSET = b"console.log('app')"


@pytest.fixture
def dist(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_bytes(INDEX)
    (root / "assets" / "app-1a2b.js").write_bytes(ASSET)
    (root / "favicon.svg").write_bytes(b"<svg/>")
    (tmp_path / "secret.txt").write_bytes(b"outside")
    monkeypatch.setattr(webui, "WEBUI_DIST_DIR", root)
    return root


def _app() -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(webui.webui_router)
    return app


def _client(peer: tuple[str, int]) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=_app(), client=peer), base_url="https://test")


@pytest.fixture
async def browser(dist) -> AsyncGenerator[AsyncClient]:
    async with _client(("127.0.0.1", 50000)) as client:
        yield client


def _assert_hardened(response) -> None:
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"


class TestServing:
    async def test_prefix_redirects_to_the_trailing_slash(self, browser):
        response = await browser.get(WEBUI_PATH_PREFIX)
        assert response.status_code == 307
        assert response.headers["location"] == f"{WEBUI_PATH_PREFIX}/"

    async def test_entry_point_is_served_uncached(self, browser):
        response = await browser.get(f"{WEBUI_PATH_PREFIX}/")
        assert response.status_code == 200
        assert response.content == INDEX
        assert response.headers["cache-control"] == "no-store"
        _assert_hardened(response)

    async def test_hashed_asset_is_immutable(self, browser):
        response = await browser.get(f"{WEBUI_PATH_PREFIX}/assets/app-1a2b.js")
        assert response.status_code == 200
        assert response.content == ASSET
        assert "immutable" in response.headers["cache-control"]
        _assert_hardened(response)

    async def test_top_level_asset_is_not_immutable(self, browser):
        response = await browser.get(f"{WEBUI_PATH_PREFIX}/favicon.svg")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"

    async def test_client_side_route_gets_the_entry_point(self, browser):
        response = await browser.get(f"{WEBUI_PATH_PREFIX}/buckets/photos")
        assert response.status_code == 200
        assert response.content == INDEX

    async def test_missing_file_is_not_found(self, browser):
        response = await browser.get(f"{WEBUI_PATH_PREFIX}/assets/missing.js")
        assert response.status_code == 404
        _assert_hardened(response)

    @pytest.mark.parametrize(
        "relpath", ["../secret.txt", "%2e%2e/secret.txt", "assets/../../secret.txt"]
    )
    async def test_path_outside_the_dist_dir_is_refused(self, browser, relpath):
        response = await browser.get(f"{WEBUI_PATH_PREFIX}/{relpath}")
        assert b"outside" not in response.content

    async def test_symlink_leaving_the_dist_dir_is_refused(self, browser, dist):
        (dist / "leak.txt").symlink_to(dist.parent / "secret.txt")
        response = await browser.get(f"{WEBUI_PATH_PREFIX}/leak.txt")
        assert response.status_code == 404

    async def test_build_without_assets_answers_not_found(self, browser, dist):
        (dist / "index.html").unlink()
        assert not webui.webui_available()
        response = await browser.get(f"{WEBUI_PATH_PREFIX}/")
        assert response.status_code == 404


class TestNetworkGate:
    async def test_remote_browser_is_refused_without_admin_networks(self, dist):
        async with _client(("192.0.2.10", 50000)) as remote:
            for path in (WEBUI_PATH_PREFIX, f"{WEBUI_PATH_PREFIX}/", f"{WEBUI_PATH_PREFIX}/x"):
                response = await remote.get(path)
                assert response.status_code == 403, path
                assert INDEX not in response.content

    async def test_refusal_is_a_page_that_says_how_to_get_in(self, dist):
        async with _client(("192.0.2.10", 50000)) as remote:
            response = await remote.get(f"{WEBUI_PATH_PREFIX}/")
        assert response.status_code == 403
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["cache-control"] == "no-store"
        _assert_hardened(response)
        page = response.text
        assert "<code>192.0.2.10</code>" in page
        assert "HSYNC_ADMIN_ALLOWED_NETWORKS=192.0.2.0/24" in page
        assert "ssh -L" in page

    async def test_refusal_escapes_the_address(self):
        page = webui._refused_page("<script>x</script>", 9753, "https")
        assert "<script>x" not in page
        assert "&lt;script&gt;" in page

    async def test_remote_browser_in_admin_networks_is_served(self, dist, monkeypatch):
        from hsync_server.config import get_settings

        monkeypatch.setenv("HSYNC_ADMIN_ALLOWED_NETWORKS", "192.0.2.0/24")
        get_settings.cache_clear()
        async with _client(("192.0.2.10", 50000)) as remote:
            response = await remote.get(f"{WEBUI_PATH_PREFIX}/")
        assert response.status_code == 200

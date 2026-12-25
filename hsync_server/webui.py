# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Static serving of the web admin console (ADR-0067).

The console is a single-page application built from ``webui/`` into
:data:`WEBUI_DIST_DIR`, which ships inside the package. Under
``WEBUI_PATH_PREFIX`` an existing asset is served as-is and any other path
without a file extension gets ``index.html``, so client-side routes survive a
reload. Every answer is limited to the console networks and carries the console
security headers.

Consumers: ``hsync_server.main`` (router inclusion, startup availability log).
"""

from __future__ import annotations

import html
import ipaddress
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from hsync_common.net import parse_ip_literal
from hsync_common.protocol.rest import WEBUI_PATH_PREFIX
from loguru import logger as log

from hsync_server.auth import console_network_allowed
from hsync_server.config import get_port
from hsync_server.rate_limiter import get_request_address

__all__ = ["SECURITY_HEADERS", "WEBUI_DIST_DIR", "webui_available", "webui_router"]

WEBUI_DIST_DIR = Path(__file__).parent / "webui_dist"
_INDEX = "index.html"
# Vite emits content-hashed file names here, so they never change in place.
_IMMUTABLE_DIR = "assets"

# Styles are allowed inline only as attributes set through the CSSOM (React
# ``style`` props), which CSP does not govern; no inline <script>/<style> runs.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}

webui_router = APIRouter(include_in_schema=False)


def webui_available() -> bool:
    """True when the console assets are part of this build."""
    return (WEBUI_DIST_DIR / _INDEX).is_file()


def _resolve_asset(relpath: str) -> Path | None:
    """The file *relpath* names inside the dist dir, or ``None``.

    Resolving and checking containment refuses ``..`` and symlinks that leave
    the directory, whatever their spelling.
    """
    root = WEBUI_DIST_DIR.resolve()
    candidate = (root / relpath).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


def _serve(path: Path, *, immutable: bool) -> FileResponse:
    cache = "public, max-age=31536000, immutable" if immutable else "no-store"
    return FileResponse(path, headers={**SECURITY_HEADERS, "Cache-Control": cache})


@webui_router.get(WEBUI_PATH_PREFIX)
async def webui_root(request: Request) -> Response:
    """Redirect to the trailing-slash URL the SPA's relative assets expect."""
    if (refused := _refuse_outside_console_networks(request)) is not None:
        return refused
    return RedirectResponse(f"{WEBUI_PATH_PREFIX}/", headers=SECURITY_HEADERS)


@webui_router.get(f"{WEBUI_PATH_PREFIX}/{{relpath:path}}")
async def webui_asset(request: Request, relpath: str) -> Response:
    """Serve a console asset, or the SPA entry point for a client-side route."""
    if (refused := _refuse_outside_console_networks(request)) is not None:
        return refused
    if not webui_available():
        return Response(status_code=404, headers=SECURITY_HEADERS)
    asset = _resolve_asset(relpath) if relpath else None
    if asset is not None:
        return _serve(asset, immutable=relpath.startswith(f"{_IMMUTABLE_DIR}/"))
    if "." in relpath.rsplit("/", 1)[-1]:
        return Response(status_code=404, headers=SECURITY_HEADERS)
    return _serve(WEBUI_DIST_DIR / _INDEX, immutable=False)


def _refuse_outside_console_networks(request: Request) -> Response | None:
    """A ``403`` page for a browser outside the console networks, else ``None``.

    The answer is a page, not the API's JSON error: whoever reads it is an
    operator opening the console for the first time, typically from another
    machine of a fresh install, and it says which setting lets them in. It names
    only what the reader already knows (their own address) and documented
    settings.
    """
    address = get_request_address(request)
    if console_network_allowed(address):
        return None
    log.warning(f"[SECURITY] Console page refused from {address}")
    return HTMLResponse(
        _refused_page(address, get_port(), request.url.scheme),
        status_code=403,
        headers={**SECURITY_HEADERS, "Cache-Control": "no-store"},
    )


def _suggested_network(address: str) -> str | None:
    """The /24 (IPv4) or /64 (IPv6) around *address*, as a starting point."""
    parsed = parse_ip_literal(address)
    if parsed is None:
        return None
    prefix = 24 if parsed.version == 4 else 64
    return str(ipaddress.ip_network(f"{parsed}/{prefix}", strict=False))


def _refused_page(address: str, port: int, scheme: str) -> str:
    shown = html.escape(address)
    network = _suggested_network(address)
    example = (
        f" For example: <code>HSYNC_ADMIN_ALLOWED_NETWORKS={html.escape(network)}</code>."
        if network
        else ""
    )
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>HSYNC Admin: not available from this address</title></head>
<body>
<h1>The web admin console is not available from this address</h1>
<p>This request came from <code>{shown}</code>. The console answers only from the
networks listed in <code>HSYNC_ADMIN_ALLOWED_NETWORKS</code>, or from the server
itself when that list is empty, as it is after a fresh install.</p>
<p>To open it from here, either:</p>
<ul>
<li>add this address or its network to <code>HSYNC_ADMIN_ALLOWED_NETWORKS</code> in the
server configuration (for a package install, <code>/etc/hsync-server/hsync-server.conf</code>)
and restart the server.{example} The same list also limits where admin tokens are
accepted; or</li>
<li>forward the port over SSH and open <code>{scheme}://localhost:{port}/admin/</code> on this
machine: <code>ssh -L {port}:127.0.0.1:{port} user@server</code>.</li>
</ul>
</body>
</html>
"""


log.info(f"Module {__name__} loaded")

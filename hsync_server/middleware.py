# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Middleware components for HSYNC Server.

This module provides middleware for request processing, including:
- Request ID generation and propagation for distributed tracing
- Strict wire-protocol version enforcement between client and server
- Pre-body authentication of transfer requests (before FastAPI spools them)
- Bounded request-body size, in-flight budgets and receive-stall deadlines
- Gzip compression of API responses that never touches transfer payloads
- ``Cache-Control: no-store`` on every admin API answer
- The limiter's default limits on routes that declare none of their own
"""

import asyncio
import json
import re
import uuid
from collections.abc import Callable, Sequence
from functools import lru_cache
from typing import Any

from hsync_common.protocol.rest import REST_API_PREFIX, REST_HEALTH_PATH, REST_METRICS_PATH
from loguru import logger as log
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from starlette.datastructures import MutableHeaders
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .auth import bearer_credentials, verify_token
from .auth_store import get_auth_store
from .config import get_expose_version_headers
from .constants import (
    HEADER_CLIENT_NAME,
    HEADER_PROTOCOL_VERSION,
    HEADER_SERVER_VERSION,
    HSYNC_VERSION,
    PROTOCOL_VERSION_REST,
    is_valid_client_name,
)
from .error_handlers import get_status_code_for_exception, retry_after_headers
from .exceptions import HSyncError
from .logger import set_request_id
from .rate_limiter import rate_limit_exceeded_handler, resolve_client_ip

_ADMIN_API_PREFIX = f"{REST_API_PREFIX}/admin/"


class AdminNoStoreMiddleware:
    """Pure ASGI middleware: no admin API answer is kept by a browser or a proxy.

    Those answers carry one-time tokens, the console's CSRF token and the
    server's whole configuration; errors included, none of them may be cached.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(_ADMIN_API_PREFIX):
            await self.app(scope, receive, send)
            return

        async def no_store(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() != b"cache-control"
                ]
                headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, no_store)


# What the API answers is data, never a page: a browser must not sniff a
# download into HTML, run anything it holds, or frame it. The console under
# WEBUI_PATH_PREFIX and the optional /docs pages set their own policy.
API_SECURITY_HEADERS: list[tuple[bytes, bytes]] = [
    (b"x-content-type-options", b"nosniff"),
    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'; sandbox"),
]
_API_PATHS = (f"{REST_API_PREFIX}/", REST_HEALTH_PATH, REST_METRICS_PATH)


class ApiSecurityHeadersMiddleware:
    """Pure ASGI middleware: every API answer is inert in a browser.

    A downloaded file is served as ``application/octet-stream`` with an
    ``attachment`` disposition, but a browser that sniffs content or opens the
    URL directly could still render a stored HTML or SVG file in the server's
    origin. ``nosniff`` and a ``sandbox`` CSP with no allowed source close that
    for downloads, delta payloads and JSON alike, errors included.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if not (path in _API_PATHS or path.startswith(_API_PATHS[0])):
            await self.app(scope, receive, send)
            return

        async def secured(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = _with_headers(message, API_SECURITY_HEADERS)
            await send(message)

        await self.app(scope, receive, secured)


# Accepted incoming correlation IDs: a narrow charset prevents log markup
# injection and header abuse through a client-controlled value. Anything else
# is replaced by a freshly generated UUID.
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


_CLIENT_NAME_KEY = HEADER_CLIENT_NAME.lower().encode("latin-1")
_PROTOCOL_VERSION_KEY = HEADER_PROTOCOL_VERSION.lower().encode("latin-1")


def _header(scope: Scope, name: bytes) -> str:
    """First value of request header *name* (lowercase bytes), ``""`` if absent."""
    for key, value in scope.get("headers", ()):
        if key == name:
            return value.decode("latin-1")
    return ""


def _with_headers(message: Message, extra: list[tuple[bytes, bytes]]) -> Message:
    """A copy of a ``http.response.start`` *message* whose *extra* headers replace any same-named."""
    names = {name for name, _ in extra}
    headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in names]
    return {**message, "headers": [*headers, *extra]}


class RequestIdMiddleware:
    """
    Pure ASGI middleware that generates and propagates request IDs for tracing.

    1. Reuses a well-formed incoming ``X-Request-ID`` or generates a UUID.
    2. Stores it in ``request.state.request_id`` and in the logging context
       for the whole request, body streaming included.
    3. Adds ``X-Request-ID`` to the response.

    Pure ASGI rather than ``BaseHTTPMiddleware``: the latter runs the rest of
    the stack in a task group with memory streams on every request, a fixed cost
    measured on every endpoint (see ``llm-wiki/modules/benchmarks.md``).

    For unhandled exceptions, Starlette's outermost ``ServerErrorMiddleware``
    builds the 500 outside this layer, so ``register_exception_handlers``
    installs a global handler that injects the header from
    ``request.state.request_id``.

    Usage:
        app.add_middleware(RequestIdMiddleware)
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _header(scope, b"x-request-id")
        if not _REQUEST_ID_RE.fullmatch(request_id):
            request_id = str(uuid.uuid4())
        # Request.state is a view of scope["state"]: exception handlers read it
        # even after the logging context is cleared below.
        scope.setdefault("state", {})["request_id"] = request_id
        response_header = [(b"x-request-id", request_id.encode("latin-1"))]

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = _with_headers(message, response_header)
            await send(message)

        set_request_id(request_id)
        try:
            await self.app(scope, receive, send_with_id)
        finally:
            set_request_id(None)


class VersionMiddleware:
    """
    Pure ASGI middleware that enforces the wire-protocol version.

    1. Validates the ``X-Client-Name`` slug when present: it must identify a
       product ("hsync-client", "hsync-android"), never an internal module or
       file, so values like "main_logic.py" are rejected with 400.
    2. Hard-fails with 426 when ``X-Protocol-Version`` is present and differs
       from the server's protocol version (there is no legacy protocol to
       negotiate down to).
    3. Adds ``X-Server-Version`` and ``X-Protocol-Version`` to every response
       only when ``HSYNC_EXPOSE_VERSION_HEADERS`` is enabled (default off: an
       exact build identifier is what an unauthenticated caller needs to target
       a known CVE).

    Missing headers are accepted so non-client consumers (health checks, the
    interactive docs, browsers) keep working; only an explicit mismatch or
    malformed value is rejected. Pure ASGI for the reason given on
    :class:`RequestIdMiddleware`.

    Usage:
        app.add_middleware(VersionMiddleware)
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Advertised only on request: the exact build identifier is otherwise
        # handed to every unauthenticated probe.
        version_headers = (
            {
                HEADER_SERVER_VERSION: HSYNC_VERSION,
                HEADER_PROTOCOL_VERSION: PROTOCOL_VERSION_REST,
            }
            if get_expose_version_headers()
            else {}
        )

        # Validate the client-name slug first: a malformed product identifier
        # is rejected outright (400), regardless of its protocol version. The
        # validation rule is the SSOT in hsync_common.constants.
        client_name = _header(scope, _CLIENT_NAME_KEY)
        if client_name and not is_valid_client_name(client_name):
            log.warning(f"Rejecting client with malformed name {client_name!r}")
            refusal = JSONResponse(
                status_code=400,
                content={"error": "Malformed client name", "client_name": client_name},
                headers=version_headers,
            )
            await refusal(scope, receive, send)
            return

        # Hard-fail on an explicit mismatch; capabilities never bridge versions.
        # The echoed value is the caller's own input; the server's version stays
        # in the log, so the 426 body carries no server-side fact.
        client_protocol = _header(scope, _PROTOCOL_VERSION_KEY)
        if client_protocol and client_protocol != PROTOCOL_VERSION_REST:
            log.warning(
                f"Rejecting client with incompatible protocol {client_protocol} "
                f"(server: {PROTOCOL_VERSION_REST})"
            )
            refusal = JSONResponse(
                status_code=426,
                content={
                    "error": "Protocol version incompatible",
                    "client_protocol_version": client_protocol,
                },
                headers=version_headers,
            )
            await refusal(scope, receive, send)
            return

        if not version_headers:
            await self.app(scope, receive, send)
            return

        extra = [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in version_headers.items()
        ]

        async def send_with_versions(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = _with_headers(message, extra)
            await send(message)

        await self.app(scope, receive, send_with_versions)


# Distinct (method, path) pairs whose endpoint is remembered. Paths carry bucket
# names and ids, so the cache is bounded: a client cycling through paths only
# costs itself a fresh match.
_ROUTE_CACHE_SIZE = 4096


class DefaultRateLimitMiddleware:
    """Pure ASGI middleware: the limiter's default limits for undecorated routes.

    A route with its own ``@limiter.limit`` is checked by that decorator; every
    other HTTP route (bucket info and creation, file delete, membership,
    ``/metrics``, ``/health``, the console pages) gets the limiter's
    ``default_limits`` here, before its body is read. The 429 is the same one
    the decorated routes answer (``rate_limiter.rate_limit_exceeded_handler``).

    It replaces slowapi's ``SlowAPIMiddleware``, which finds the endpoint by
    matching ``app.routes``: FastAPI lists only included-router wrappers there,
    so it found no endpoint and exempted every route. The endpoint is therefore
    matched against *routes*, the app's own leaf routes, and the result cached
    per method and path. Pure ASGI also spares the per-request task group of
    ``BaseHTTPMiddleware``.

    Usage:
        app.add_middleware(DefaultRateLimitMiddleware, routes=[...])
    """

    def __init__(self, app: ASGIApp, *, routes: Sequence[BaseRoute]) -> None:
        self.app = app
        self._routes = tuple(route for route in routes if hasattr(route, "endpoint"))
        self._endpoint_for = lru_cache(maxsize=_ROUTE_CACHE_SIZE)(self._match_endpoint)

    def _match_endpoint(self, method: str, path: str, root_path: str) -> Callable[..., Any] | None:
        """The endpoint of the route that fully matches, or ``None``."""
        probe: Scope = {"type": "http", "method": method, "path": path, "root_path": root_path}
        for route in self._routes:
            match, _ = route.matches(probe)
            if match is Match.FULL:
                return route.endpoint  # type: ignore[attr-defined, no-any-return]
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limiter: Limiter = scope["app"].state.limiter
        endpoint = self._endpoint_for(scope["method"], scope["path"], scope.get("root_path", ""))
        if not limiter.enabled or endpoint is None or not _uses_default_limits(limiter, endpoint):
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        try:
            limiter._check_request_limit(request, endpoint, True)
        except RateLimitExceeded as exc:
            refusal = await rate_limit_exceeded_handler(request, exc)
            await refusal(scope, receive, send)
            return
        current_limit = getattr(request.state, "view_rate_limit", None)

        async def send_with_limit_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(raw=list(message.get("headers", [])))
                limiter._inject_asgi_headers(headers, current_limit)  # type: ignore[arg-type]
                message = {**message, "headers": headers.raw}
            await send(message)

        await self.app(scope, receive, send_with_limit_headers)


def _uses_default_limits(limiter: Limiter, endpoint: Callable[..., Any]) -> bool:
    """True unless *endpoint* is exempt or declares its own limit (slowapi's rule)."""
    name = f"{endpoint.__module__}.{endpoint.__name__}"
    return name not in limiter._exempt_routes and name not in limiter._route_limits


_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


def _is_multipart(scope: Scope) -> bool:
    """True when the request announces a multipart transfer body."""
    for name, value in scope.get("headers", []):
        if name == b"content-type":
            return value.lower().startswith(b"multipart/form-data")
    return False


def carries_transfer_payload(scope: Scope, large_body_suffixes: tuple[str, ...]) -> bool:
    """True when the body may legitimately reach the large cap.

    Shared by the size middleware and the pre-body gate so the two cannot drift
    on which requests are treated as transfers.
    """
    if _is_multipart(scope):
        return True
    path = scope.get("path", "")
    return any(path.endswith(suffix) for suffix in large_body_suffixes)


class PreAuthBodyMiddleware:
    """Authenticate a transfer body before FastAPI reads or spools it.

    FastAPI reads ``request.form()``/``request.body()`` before resolving the
    authentication dependency, so an unauthenticated multipart upload would be
    fully received before the endpoint could reject it. This gate looks at the
    ``Authorization`` header first and answers the same status and body the
    dependency would (401 for a missing/other/empty Bearer, 401 for an invalid
    token, 429 when the client network exhausted its failed-verification
    budget) without consuming a single body byte. The endpoint still verifies
    afterwards.

    It is fail-closed for every transfer-carrying body; only authenticated
    requests reach the size middleware and its in-flight budget.

    Usage:
        app.add_middleware(
            PreAuthBodyMiddleware,
            large_body_suffixes=(...),
        )
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        large_body_suffixes: tuple[str, ...],
    ) -> None:
        self._app = app
        self._large_body_suffixes = large_body_suffixes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        if scope.get("method", "") not in _BODY_METHODS:
            await self._app(scope, receive, send)
            return
        if not carries_transfer_payload(scope, self._large_body_suffixes):
            await self._app(scope, receive, send)
            return

        token = bearer_credentials(scope.get("headers", ()))
        if token is None:
            await _send_json(
                send,
                401,
                {"detail": "Not authenticated"},
                {"WWW-Authenticate": "Bearer"},
            )
            return
        client = scope.get("client")
        client_key = _resolve_scope_client_ip(
            client[0] if client else None, scope.get("headers", [])
        )
        try:
            await asyncio.to_thread(verify_token, token, get_auth_store(), client_key=client_key)
        except HSyncError as exc:
            await _send_json(
                send, get_status_code_for_exception(exc), exc.to_dict(), retry_after_headers(exc)
            )
            return
        await self._app(scope, receive, send)


class MaxRequestSizeMiddleware:
    """Reject HTTP request bodies larger than the applicable cap before they are buffered.

    FastAPI reads and spools the entire request body — multipart file parts
    included — *before* it resolves the authentication dependency, so the
    per-endpoint size checks run too late to bound what a client can make the
    server store in memory or in a spool file.

    Two caps apply, chosen from the request shape: only a
    ``multipart/form-data`` body (or any body on a path listed in
    ``large_body_suffixes``: the delta signature batch, the blocks of a transfer
    session) carries a
    transfer payload and earns the large cap, while every other body (JSON
    metadata, form fields) is held to ``metadata_max_size``. A body that is
    never read is never spooled, so a caller cannot dodge the small cap by
    declaring multipart on a metadata route — that route simply stops reading
    before the payload is transferred, and the large path stays bounded by the
    in-flight budget below.

    The in-flight budget bounds how many large bodies are received at once
    (process-wide and per client IP), so a set of authenticated or forged
    requests cannot pin the whole disk budget simultaneously.

    ``max_size <= 0`` and ``metadata_max_size <= 0`` disable their caps; a
    non-positive budget disables that budget. Each limit stands alone: without a
    size cap, the budgets and the stall deadline still apply.

    Usage:
        app.add_middleware(
            MaxRequestSizeMiddleware,
            max_size=...,
            metadata_max_size=...,
            max_in_flight=...,
            max_in_flight_per_ip=...,
        )
    """

    def __init__(
        self,
        app: ASGIApp,
        max_size: int,
        *,
        metadata_max_size: int = 0,
        large_body_suffixes: tuple[str, ...] = (),
        max_in_flight: int = 0,
        max_in_flight_per_ip: int = 0,
        stall_timeout_s: float = 0,
    ) -> None:
        self._app = app
        self._max_size = max_size
        self._metadata_max_size = metadata_max_size
        # Endpoints that carry a large payload in a *non-multipart* body (the
        # delta signature batches, session blocks) keep the large cap.
        self._large_body_suffixes = large_body_suffixes
        self._max_in_flight = max_in_flight
        self._max_in_flight_per_ip = max_in_flight_per_ip
        # Seconds without progress before a body receive is abandoned; 0 keeps
        # the old unbounded wait.
        self._stall_timeout_s = stall_timeout_s
        self._in_flight = 0
        self._in_flight_per_ip: dict[str, int] = {}

    def _effective_limit(self, large: bool) -> int:
        """Size cap for this request, or ``0`` when it is unbounded."""
        if large:
            return self._max_size
        if self._metadata_max_size > 0:
            return self._metadata_max_size
        return self._max_size

    def _declared_body_exceeds(self, scope: Scope, max_size: int) -> bool:
        """True when a declared ``Content-Length`` is already over the cap."""
        return any(
            name == b"content-length" and _declared_length_exceeds(value, max_size)
            for name, value in scope.get("headers", [])
        )

    def _acquire_transfer_slot(self, scope: Scope, large: bool) -> tuple[str, bool] | None:
        """Reserve the in-flight slot for a body that earned the large cap.

        Every such body takes a slot, multipart or not: a large JSON body (the
        delta signature batch) is parsed whole in memory, so leaving it out of
        the budget let concurrent requests each hold up to the upload cap.

        Returns ``(client_ip, holds_slot)``, or ``None`` when the budget is
        exhausted. A metadata body needs no slot and returns ``("", False)``.
        """
        if not (large and scope.get("method", "") in _BODY_METHODS):
            return "", False
        client = scope.get("client")
        peer = client[0] if client else None
        client_ip = _resolve_scope_client_ip(peer, scope.get("headers", []))
        if not self._try_acquire_slot(client_ip):
            return None
        return client_ip, True

    def _try_acquire_slot(self, client_ip: str) -> bool:
        """Reserve an in-flight transfer slot for *client_ip*."""
        if self._max_in_flight > 0 and self._in_flight >= self._max_in_flight:
            return False
        if (
            self._max_in_flight_per_ip > 0
            and self._in_flight_per_ip.get(client_ip, 0) >= self._max_in_flight_per_ip
        ):
            return False
        self._in_flight += 1
        self._in_flight_per_ip[client_ip] = self._in_flight_per_ip.get(client_ip, 0) + 1
        return True

    def _release_slot(self, client_ip: str) -> None:
        """Return an in-flight slot to the shared budget."""
        self._in_flight = max(self._in_flight - 1, 0)
        remaining = self._in_flight_per_ip.get(client_ip, 0) - 1
        if remaining > 0:
            self._in_flight_per_ip[client_ip] = remaining
        else:
            self._in_flight_per_ip.pop(client_ip, None)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        large = carries_transfer_payload(scope, self._large_body_suffixes)
        max_size = self._effective_limit(large)
        if max_size > 0 and self._declared_body_exceeds(scope, max_size):
            await _send_request_too_large(send)
            return

        acquired = self._acquire_transfer_slot(scope, large)
        if acquired is None:
            await _send_server_busy(send)
            return
        client_ip, holds_slot = acquired
        await self._serve(scope, receive, send, max_size, client_ip, holds_slot)

    async def _serve(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        max_size: int,
        client_ip: str,
        holds_slot: bool,
    ) -> None:
        """Forward the request with the body cap, stall deadline and slot release."""
        received = 0
        body_complete = False

        async def limited_receive() -> Message:
            nonlocal received, body_complete
            # Past the body, a receive only waits for the client to disconnect,
            # as a streaming response does for as long as it lasts.
            if self._stall_timeout_s > 0 and not body_complete:
                try:
                    message = await asyncio.wait_for(receive(), self._stall_timeout_s)
                except TimeoutError as exc:
                    raise _RequestBodyTimeout from exc
            else:
                message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if 0 < max_size < received:
                    raise _RequestBodyTooLarge
                body_complete = not message.get("more_body", False)
            return message

        response_started = False

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self._app(scope, limited_receive, tracking_send)
        except _RequestBodyTooLarge:
            if response_started:
                raise
            await _send_request_too_large(send)
        except _RequestBodyTimeout:
            if response_started:
                raise
            await _send_request_timeout(send)
        finally:
            if holds_slot:
                self._release_slot(client_ip)


class _RequestBodyTimeout(BaseException):
    """Internal signal: a body receive made no progress within the deadline.

    ``BaseException`` for the same reason as ``_RequestBodyTooLarge``: FastAPI
    would otherwise turn it into a generic 400 before the middleware answers.
    """


class _RequestBodyTooLarge(BaseException):
    """Internal signal raised by :class:`MaxRequestSizeMiddleware`.

    Subclasses :class:`BaseException` deliberately: FastAPI converts any
    ``Exception`` raised while parsing the request body into a generic 400,
    which would swallow the signal before the middleware can answer 413.
    """


def _declared_length_exceeds(value: bytes, max_size: int) -> bool:
    """True when a ``Content-Length`` header value is a number above the cap."""
    try:
        return int(value) > max_size
    except ValueError:
        return False


def _resolve_scope_client_ip(peer: str | None, headers: list[tuple[bytes, bytes]]) -> str:
    """Client IP of a raw ASGI scope, honouring the trusted-proxy rule."""
    forwarded_for = None
    for name, value in headers:
        if name == b"x-forwarded-for":
            forwarded_for = value.decode("latin-1")
            break
    return resolve_client_ip(peer, forwarded_for)


async def _send_server_busy(send: Send) -> None:
    """Emit 503 when the in-flight transfer budget is exhausted."""
    body = b'{"error": "HSYNC-1007", "message": "Too many transfers in flight"}'
    await send(
        {
            "type": "http.response.start",
            "status": 503,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"retry-after", b"1"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _send_request_timeout(send: Send) -> None:
    """Emit 408 when a body receive stalls past the configured deadline."""
    body = b'{"error": "HSYNC-1009", "message": "Request body receive timed out"}'
    await send(
        {
            "type": "http.response.start",
            "status": 408,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _send_json(
    send: Send,
    status_code: int,
    body: dict[str, object],
    headers: dict[str, str] | None = None,
) -> None:
    """Emit a JSON response on the raw ASGI channel.

    Shared by the pre-body gate so every refusal it writes has the same shape as
    the endpoint handlers' bodies.
    """
    payload = json.dumps(body).encode()
    raw_headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(payload)).encode()),
    ]
    if headers:
        raw_headers.extend(
            (name.lower().encode(), value.encode()) for name, value in headers.items()
        )
    await send({"type": "http.response.start", "status": status_code, "headers": raw_headers})
    await send({"type": "http.response.body", "body": payload})


async def _send_request_too_large(send: Send) -> None:
    """Emit a minimal 413 JSON response on the raw ASGI channel."""
    body = b'{"error": "HSYNC-1006", "message": "Request body too large"}'
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


# Request paths that stream hsync payload *bytes*: the full-file download and
# the delta literal-payload download. Those bodies are not API metadata: their
# coding is part of the wire protocol (plain ``identity`` or
# ``Content-Encoding: zstd``, see
# hsync-common/docs/internal/adr/0010-zstandard-compression.md), and the client
# aborts a download on any other coding (hsync_client/transfer/download.py). A generic
# HTTP compressor must therefore never re-encode them.
_TRANSFER_PAYLOAD_PATH = re.compile(
    r"^/api/v1/buckets/[^/]+/files/(?:download|delta/data/[^/]+|stream-reads/[^/]+/blocks)$"
)


GZIP_COMPRESS_LEVEL = 6
"""zlib's default speed/size balance for API responses (see TransferAwareGZipMiddleware)."""


class TransferAwareGZipMiddleware:
    """
    Compress API responses with gzip but never hsync transfer payloads.

    Thin wrapper around Starlette's ``GZipMiddleware``: responses to the
    transfer endpoints (``…/files/download``, ``…/files/stream-reads/{id}/blocks`` and
    ``…/files/delta/data/{token}``) bypass the compressor and reach the client
    byte-identical, while every other response keeps the size-based gzip
    behaviour.

    The exclusion is not an optimization but a contract requirement. The
    download endpoints are the only surface where the response coding belongs
    to the sync protocol, and the client enforces it strictly: it accepts
    ``identity`` or ``zstd`` and fails the transfer on anything else. Gzip would
    also replace ``Content-Length`` with chunked transfer, invalidating the
    Range/resume byte offsets the client relies on.

    Note that ``GZipMiddleware`` compresses the *first body chunk* of a streamed
    response regardless of its size, so a small file download would still be
    advertised as ``Content-Encoding: gzip``; path exclusion is the only
    reliable boundary (the response content type is guessed from the file name).

    The level is zlib's own default (6), not Starlette's 9: on a large file
    listing level 9 costs ~1.7x the CPU for a body ~0.4% smaller, and that
    CPU runs on the single event loop (chunks under Starlette's thread minimum
    compress inline).

    Usage:
        app.add_middleware(TransferAwareGZipMiddleware, minimum_size=1000)
    """

    def __init__(
        self, app: ASGIApp, minimum_size: int = 1000, compresslevel: int = GZIP_COMPRESS_LEVEL
    ) -> None:
        self._app = app
        self._gzip = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and _TRANSFER_PAYLOAD_PATH.match(str(scope.get("path", ""))):
            await self._app(scope, receive, send)
            return
        await self._gzip(scope, receive, send)

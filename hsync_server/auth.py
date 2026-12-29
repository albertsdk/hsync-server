# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Authentication and authorization for HSYNC Server.

Provides:
- ``AuthContext``: the identity populated on ``request.state`` after verify.
- ``verify_token``: shared token verification (REST + WS).
- ``verify_api_key``: FastAPI dependency (Bearer, or the console session
  cookie when no Bearer is sent → ``AuthContext``).
- ``verify_session``: web admin console session verification (ADR-0067).
- ``require_admin``: FastAPI dependency for admin-only endpoints.

Consumers: ``hsync_server.routers`` (auth_router), ``hsync_server.api``
(buckets, files, events, admin, members), ``hsync_server.api.events`` (WS).
"""

from __future__ import annotations

import hmac
import ipaddress
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.security.utils import get_authorization_scheme_param
from hsync_common.net import parse_ip_literal
from hsync_common.protocol.rest import (
    ADMIN_SESSION_COOKIE,
    HEADER_ADMIN_BACKGROUND,
    HEADER_ADMIN_CSRF,
)
from loguru import logger as log

from hsync_server.admin_sessions import admin_sessions
from hsync_server.auth_store import (
    AccountRow,
    AuthStore,
    get_auth_store,
    parse_token,
)
from hsync_server.config import get_admin_networks, get_webui_enabled
from hsync_server.exceptions import (
    AuthRateLimitedError,
    ForbiddenError,
    InvalidApiKeyError,
    MissingApiKeyError,
)
from hsync_server.rate_limiter import auth_attempt_limiter, get_client_ip, get_request_address

__all__ = [
    "AuthContext",
    "account_is_live",
    "admin_network_allowed",
    "bearer_credentials",
    "console_network_allowed",
    "require_admin",
    "session_is_live",
    "verify_api_key",
    "verify_session",
    "verify_token",
]

# =============================================================================
# AuthContext
# =============================================================================


@dataclass(frozen=True)
class AuthContext:
    """The authenticated identity attached to ``request.state.auth``.

    ``key_kind`` records which secret was presented: ``"active"`` or
    ``"prior"`` (the previous key inside a rotation grace window). A long-lived
    session must re-check the grace deadline itself, because the account row no
    longer changes when the window lapses.
    """

    id: str
    name: str
    role: str
    key_generation: int
    key_kind: str = "active"
    prior_expires_at: int | None = None


# =============================================================================
# Token verification (shared REST + WS)
# =============================================================================


def _reject(client_key: str | None) -> InvalidApiKeyError | AuthRateLimitedError:
    """Build the refusal of a failed verification and charge it to *client_key*.

    Within the budget the failure is charged and answered as invalid; once the
    network has spent it, the answer is ``AuthRateLimitedError`` (429 / close
    1013) with the delay until it refills. ``None`` (an internal caller with no
    network peer) is never limited.
    """
    if client_key is None:
        return InvalidApiKeyError()
    if auth_attempt_limiter.exhausted(client_key):
        log.warning(f"[SECURITY] Failed token verification budget exhausted for {client_key}")
        return AuthRateLimitedError(auth_attempt_limiter.retry_after(client_key))
    auth_attempt_limiter.charge(client_key)
    return InvalidApiKeyError()


def verify_token(
    token: str,
    store: AuthStore,
    *,
    client_key: str | None = None,
) -> AuthContext:
    """Verify a bearer/ws token and return the :class:`AuthContext`.

    Raises ``InvalidApiKeyError`` on any failure. The account row is read on
    every call, so status, generation and expiry are always current.
    ``client_key`` (``hsync_common.net.source_budget_key``) is charged for every
    malformed token, unknown account or wrong secret; once it has spent that
    budget its failures raise ``AuthRateLimitedError`` instead. A valid token is
    never charged and never refused, so a client sharing its network with a
    prober keeps working.

    Consumers: ``hsync_server.auth.verify_api_key`` (REST),
    ``hsync_server.api.events`` (WS handshake), and
    ``hsync_server.middleware.PreAuthBodyMiddleware`` (pre-body gate).
    """
    parsed = parse_token(token)
    if parsed is None:
        raise _reject(client_key)

    account_id, secret = parsed
    account = store.get_account(account_id)
    if account is None:
        raise _reject(client_key)

    verified_kind = store.verify_secret_with_kind(secret, account)
    if verified_kind is None:
        log.warning(
            f"[SECURITY] Invalid API key for account {account.id} "
            f"(name={account.name}, prefix={account.key_prefix})"
        )
        raise _reject(client_key)

    ctx = _check_account(account, account.key_generation, verified_kind)
    if ctx is None:
        raise InvalidApiKeyError
    return ctx


def account_is_live(account: AccountRow, generation: int | None = None) -> bool:
    """Pure liveness predicate for an authenticated account.

    True when the account is ``active``, its key has not expired, and — when
    *generation* is given — the token's generation still matches the account's
    (so a rotated or revoked token is rejected). Shared by the REST/CLI auth
    path and the per-frame WebSocket re-check so the two cannot drift.
    """
    if account.status != "active":
        return False
    if generation is not None and account.key_generation != generation:
        return False
    now = int(time.time())
    return account.key_expires_at is None or now < account.key_expires_at


def session_is_live(account: AccountRow, ctx: AuthContext) -> bool:
    """Liveness of a **long-lived session** opened with *ctx*.

    Extends :func:`account_is_live` with the grace window of a prior key (a
    session authenticated with the previous secret stops as soon as that window
    lapses, though the account row is unchanged until the next rotation) and
    with the role: what a session may reach, and from which network, was
    decided for the role it was opened with, so a role change ends it.
    Consumers: the WebSocket per-frame/per-broadcast re-checks.
    """
    if account.role != ctx.role:
        return False
    generation = None if ctx.key_kind == "prior" else ctx.key_generation
    if not account_is_live(account, generation):
        return False
    if ctx.key_kind != "prior":
        return True
    return ctx.prior_expires_at is not None and int(time.time()) < ctx.prior_expires_at


def _check_account(account: AccountRow, gen_at_verify: int, key_kind: str) -> AuthContext | None:
    """Check status/generation/expiry after hash verification.

    Returns ``AuthContext`` on success, ``None`` on failure.
    """
    now = int(time.time())

    if key_kind == "prior":
        # A prior key is accepted only inside its grace window; its generation
        # intentionally differs, so the generation check is skipped.
        if not account.prior_expires_at or now >= account.prior_expires_at:
            return None
        generation: int | None = None
    else:
        generation = gen_at_verify

    if not account_is_live(account, generation):
        if account.status != "active":
            log.warning(f"[SECURITY] Account {account.id} (name={account.name}) is disabled")
        elif account.key_expires_at is not None and now >= account.key_expires_at:
            log.warning(
                f"[SECURITY] Key for account {account.id} (name={account.name}) has expired"
            )
        return None

    return AuthContext(
        id=account.id,
        name=account.name,
        role=account.role,
        key_generation=account.key_generation,
        key_kind=key_kind,
        prior_expires_at=account.prior_expires_at if key_kind == "prior" else None,
    )


def admin_network_allowed(address: str) -> bool:
    """True when an admin token may be used from *address*.

    ``HSYNC_ADMIN_ALLOWED_NETWORKS`` empty = every network. Otherwise the client
    address (``rate_limiter.resolve_client_address``) must fall inside one of the
    listed networks; an address that cannot be parsed is refused. An admin token
    reaches every bucket and the account API, so a leaked one is only usable
    from the operator's own networks.

    Consumers: :func:`verify_api_key` (REST) and ``hsync_server.api.events``
    (WebSocket handshake).
    """
    networks = get_admin_networks()
    if not networks:
        return True
    return _address_in(address, networks)


def console_network_allowed(address: str) -> bool:
    """True when the web admin console may answer *address* (ADR-0067).

    The console is a page any browser on the network can load, so it is
    narrower than the token rule: ``HSYNC_ADMIN_ALLOWED_NETWORKS``, or loopback
    only when that list is empty.

    Consumers: :func:`verify_session`, ``hsync_server.api.admin_session`` (login)
    and ``hsync_server.webui`` (static assets).
    """
    return _address_in(address, get_admin_networks() or _LOOPBACK_NETWORKS)


_LOOPBACK_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
)


def _address_in(
    address: str, networks: Iterable[ipaddress.IPv4Network | ipaddress.IPv6Network]
) -> bool:
    """True when *address* parses and falls inside one of *networks*."""
    parsed = parse_ip_literal(address)
    if parsed is None:
        return False
    return any(parsed in network for network in networks)


# =============================================================================
# FastAPI dependencies
# =============================================================================

_bearer = HTTPBearer(auto_error=False)


def bearer_credentials(headers: Iterable[tuple[bytes, bytes]]) -> str | None:
    """Raw Bearer credential from an ASGI header list, or ``None``.

    Mirrors ``HTTPBearer(auto_error=False)``: a missing header, another scheme
    and an empty credential all yield ``None``. The pre-body gate uses this so
    its refusal matches exactly what the dependency would have answered.

    Consumers: ``hsync_server.middleware.PreAuthBodyMiddleware``.
    """
    authorization: str | None = None
    for name, value in headers:
        if name.lower() == b"authorization":
            authorization = value.decode("latin-1")
            break
    scheme, credentials = get_authorization_scheme_param(authorization)
    if not (authorization and scheme and credentials) or scheme.lower() != "bearer":
        return None
    return credentials


def verify_api_key(
    request: Request,
    token: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> AuthContext:
    """FastAPI dependency: Bearer token → ``AuthContext``.

    ``HTTPBearer(auto_error=False)`` returns ``None`` for a missing header,
    another scheme or an empty credential, so all three answer 401 with
    ``WWW-Authenticate``; the empty-credentials branch below is retained as a
    defence if the dependency is ever overridden. An invalid token answers 401.
    """
    if token is None:
        if request.cookies.get(ADMIN_SESSION_COOKIE) is not None:
            return verify_session(request)
        raise _not_authenticated()

    credentials = token.credentials
    if not credentials:
        log.warning("Authentication attempt with empty Bearer credentials")
        raise MissingApiKeyError

    store = get_auth_store()
    ctx = verify_token(credentials, store, client_key=get_client_ip(request))
    if ctx.role == "admin" and not admin_network_allowed(get_request_address(request)):
        log.warning(
            f"[SECURITY] Admin token for {ctx.name} refused from {get_request_address(request)}"
        )
        raise ForbiddenError
    request.state.auth = ctx

    # Throttled last_used_at update.
    store.touch_last_used(ctx.id)

    return ctx


def _not_authenticated() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


def verify_session(request: Request) -> AuthContext:
    """FastAPI dependency: console session cookie → ``AuthContext`` (ADR-0067).

    The session only proves the browser logged in; the account behind it is
    re-read on every request, so a disabled, rotated, expired or demoted admin
    loses its sessions at once, as it loses its tokens. A state-changing method
    must echo the session's CSRF token, and a request carrying
    ``HEADER_ADMIN_BACKGROUND`` leaves the idle deadline where it was. A
    missing, expired or orphaned session
    answers 401; the wrong network or a bad CSRF token answers 403.

    Consumers: :func:`verify_api_key` (cookie fallback) and
    ``hsync_server.api.admin_session``.
    """
    session_id = request.cookies.get(ADMIN_SESSION_COOKIE)
    if not get_webui_enabled() or not session_id:
        raise _not_authenticated()
    address = get_request_address(request)
    if not console_network_allowed(address):
        log.warning(f"[SECURITY] Console session refused from {address}")
        raise ForbiddenError
    # A refresh the page sent on its own is not the operator's activity.
    background = request.headers.get(HEADER_ADMIN_BACKGROUND) == "1"
    session = admin_sessions.lookup(session_id, touch=not background)
    if session is None:
        raise _not_authenticated()
    store = get_auth_store()
    account = store.get_account(session.account_id)
    if (
        account is None
        or account.role != "admin"
        or not account_is_live(account, session.key_generation)
    ):
        admin_sessions.revoke(session_id)
        raise _not_authenticated()
    if request.method not in _SAFE_METHODS and not hmac.compare_digest(
        request.headers.get(HEADER_ADMIN_CSRF, ""), session.csrf_token
    ):
        log.warning(f"[SECURITY] Console request without a valid CSRF token from {address}")
        raise ForbiddenError
    ctx = AuthContext(
        id=account.id,
        name=account.name,
        role=account.role,
        key_generation=account.key_generation,
    )
    request.state.auth = ctx
    request.state.admin_session = session
    store.touch_last_used(ctx.id)
    return ctx


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def require_admin(
    ctx: Annotated[AuthContext, Depends(verify_api_key)],
) -> AuthContext:
    """Dependency: caller must be ``role=admin``."""
    if ctx.role != "admin":
        raise ForbiddenError
    return ctx

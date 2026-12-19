# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Authentication and authorization for HSYNC Server.

Provides:
- ``AuthContext``: the identity populated on ``request.state`` after verify.
- ``verify_token``: shared token verification (REST + WS), with a KDF cache.
- ``verify_api_key``: FastAPI dependency (Bearer → ``AuthContext``).
- ``require_admin``: FastAPI dependency for admin-only endpoints.

Consumers: ``hsync_server.routers`` (auth_router), ``hsync_server.api``
(buckets, files, events, admin, members), ``hsync_server.api.events`` (WS).
"""

from __future__ import annotations

import ipaddress
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.security.utils import get_authorization_scheme_param
from hsync_common.hashing import sha256_hex
from loguru import logger as log

from hsync_server.auth_store import (
    _DUMMY_PHC,
    AccountRow,
    AuthStore,
    _verify_secret,
    get_auth_store,
    parse_token,
)
from hsync_server.config import (
    get_admin_networks,
    get_max_concurrent_kdf,
    get_preauth_kdf_wait_seconds,
)
from hsync_server.exceptions import (
    AuthRateLimitedError,
    ForbiddenError,
    InvalidApiKeyError,
    KdfBudgetExceeded,
    MissingApiKeyError,
)
from hsync_server.rate_limiter import auth_attempt_limiter, get_client_ip, get_request_address

__all__ = [
    "AuthContext",
    "account_is_live",
    "admin_network_allowed",
    "bearer_credentials",
    "require_admin",
    "session_is_live",
    "verify_api_key",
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
# KDF concurrency gate
# =============================================================================

# One scrypt verification allocates ~128 MB at the production parameters, so a
# burst of invalid tokens would pin gigabytes before any per-IP rate limit
# applied. Every verification (valid, prior and dummy alike) takes this gate.
_KDF_GATE = threading.BoundedSemaphore(get_max_concurrent_kdf())


@contextmanager
def _kdf_slot(wait_s: float | None = None) -> Iterator[None]:
    """Serialise scrypt work within the configured concurrency budget.

    ``None`` blocks until a slot is free (REST dependency and WS handshake keep
    this behaviour). ``0`` fails immediately; a positive value waits at most that
    long and then fails. The bounded form lets the pre-body gate refuse (503)
    instead of queueing scrypt work behind an unauthenticated flood.
    """
    if wait_s is None:
        with _KDF_GATE:
            yield
        return
    acquired = _KDF_GATE.acquire(timeout=wait_s) if wait_s > 0 else _KDF_GATE.acquire(False)
    if not acquired:
        raise KdfBudgetExceeded
    try:
        yield
    finally:
        _KDF_GATE.release()


# =============================================================================
# KDF cache (in-process, keyed by SHA-256(token))
# =============================================================================

_CACHE_MAX_ENTRIES = 10000
# (account_id, generation_at_verify, key_kind, prior_key_hash)
# ``prior_key_hash`` is empty for active entries and the tested prior PHC hash
# for prior entries, so a cache hit can be invalidated when a later rotation
# replaces the prior secret (see verify_token).
_cache: dict[str, tuple[str, int, str, str]] = {}
_cache_lock = threading.Lock()


def _cache_key(token: str) -> str:
    return sha256_hex(token)


def _cache_get(token: str) -> tuple[str, int, str, str] | None:
    with _cache_lock:
        return _cache.get(_cache_key(token))


def _cache_put(
    token: str, account_id: str, generation: int, key_kind: str, prior_key_hash: str = ""
) -> None:
    with _cache_lock:
        # Bound the cache to avoid unbounded growth.
        if len(_cache) > _CACHE_MAX_ENTRIES:
            _cache.clear()
        _cache[_cache_key(token)] = (account_id, generation, key_kind, prior_key_hash)


def _cache_evict_account(account_id: str) -> None:
    """Evict all cache entries for an account (on rotate/disable/delete)."""
    with _cache_lock:
        to_remove = [k for k, (aid, _, _, _) in _cache.items() if aid == account_id]
        for k in to_remove:
            _cache.pop(k, None)


def reset_auth_cache() -> None:
    """Clear the KDF cache (tests)."""
    with _cache_lock:
        _cache.clear()


# =============================================================================
# Token verification (shared REST + WS)
# =============================================================================


def _charge_attempt(client_key: str | None) -> None:
    """Charge one full verification to *client_key*'s budget, before any scrypt.

    ``None`` (an internal caller with no network peer) is never limited.
    """
    if client_key is not None and not auth_attempt_limiter.allow(client_key):
        log.warning(f"[SECURITY] Token verification budget exhausted for {client_key}")
        raise AuthRateLimitedError(auth_attempt_limiter.retry_after(client_key))


def verify_token(
    token: str,
    store: AuthStore,
    *,
    kdf_wait_s: float | None = None,
    client_key: str | None = None,
) -> AuthContext:
    """Verify a bearer/ws token and return the :class:`AuthContext`.

    Raises ``InvalidApiKeyError`` on any failure.  The KDF cache stores
    ``(account_id, generation_at_verify, key_kind, prior_key_hash)``; prior
    entries are bound to the tested prior hash so a rotation invalidates them.
    On every call the account row is re-read from the DB to check status,
    generation, and expiry.

    ``kdf_wait_s`` bounds the scrypt admission (``None`` = block); network entry
    points pass a finite wait so a saturated budget answers 503 instead of
    queueing. ``client_key`` (``rate_limiter.client_budget_key``) is charged one
    attempt before every scrypt run, including the dummy one; a cache hit costs
    nothing (``AuthRateLimitedError`` when the budget is exhausted).

    Consumers: ``hsync_server.auth.verify_api_key`` (REST),
    ``hsync_server.api.events`` (WS handshake), and
    ``hsync_server.middleware.PreAuthBodyMiddleware`` (pre-body gate).
    """
    parsed = parse_token(token)
    if parsed is None:
        _charge_attempt(client_key)
        _dummy_verify(kdf_wait_s)
        raise InvalidApiKeyError

    account_id, secret = parsed

    # Try cache first.
    cached = _cache_get(token)
    if cached is not None:
        cached_id, gen_at_verify, key_kind, prior_fp = cached
        if cached_id == account_id:
            account = store.get_account(account_id)
            # A prior entry is trusted only while the account's current prior
            # hash is unchanged: a later rotation replaces it, so the cached
            # fingerprint stops matching and falls through to a full verify —
            # otherwise a rotated-out key would stay accepted through the new
            # grace window (revocation bypass).
            if account is not None and (key_kind == "active" or account.prior_key_hash == prior_fp):
                ctx = _check_account(account, gen_at_verify, key_kind)
                if ctx is not None:
                    return ctx
            # Cache stale — fall through to full verify.

    # Full verify (scrypt).
    _charge_attempt(client_key)
    account = store.get_account(account_id)
    if account is None:
        _dummy_verify(kdf_wait_s)
        raise InvalidApiKeyError

    verified_kind: str | None = None
    with _kdf_slot(kdf_wait_s):
        verified_kind = store.verify_secret_with_kind(secret, account)
    if verified_kind is None:
        log.warning(
            f"[SECURITY] Invalid API key for account {account.id} "
            f"(name={account.name}, prefix={account.key_prefix})"
        )
        raise InvalidApiKeyError

    # Cache the KDF result. Prior entries carry the tested prior hash so a later
    # rotation invalidates them; a repeated request within the same grace window
    # then costs no scrypt.
    prior_fp = (account.prior_key_hash or "") if verified_kind == "prior" else ""
    _cache_put(token, account_id, account.key_generation, verified_kind, prior_fp)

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

    Extends :func:`account_is_live` with the grace window of a prior key: a
    session authenticated with the previous secret must stop as soon as that
    window lapses, even though the account row itself is unchanged until the
    next rotation. Consumers: the WebSocket per-frame/per-broadcast re-checks.
    """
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


def _dummy_verify(wait_s: float | None = None) -> None:
    """Burn CPU to match a real scrypt verify (anti-enumeration).

    Uses the precomputed dummy PHC hash from auth_store for a single
    scrypt verify — exactly the same cost as a real verify — inside the same
    concurrency gate, so malformed tokens cannot bypass the KDF budget.
    ``wait_s`` is forwarded to the gate (see ``_kdf_slot``).
    """
    with _kdf_slot(wait_s):
        _verify_secret("hsync-dummy", _DUMMY_PHC)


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
    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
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
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    credentials = token.credentials
    if not credentials:
        log.warning("Authentication attempt with empty Bearer credentials")
        raise MissingApiKeyError

    store = get_auth_store()
    ctx = verify_token(
        credentials,
        store,
        kdf_wait_s=get_preauth_kdf_wait_seconds(),
        client_key=get_client_ip(request),
    )
    if ctx.role == "admin" and not admin_network_allowed(get_request_address(request)):
        log.warning(
            f"[SECURITY] Admin token for {ctx.name} refused from {get_request_address(request)}"
        )
        raise ForbiddenError
    request.state.auth = ctx

    # Throttled last_used_at update.
    store.touch_last_used(ctx.id)

    return ctx


def require_admin(
    ctx: Annotated[AuthContext, Depends(verify_api_key)],
) -> AuthContext:
    """Dependency: caller must be ``role=admin``."""
    if ctx.role != "admin":
        raise ForbiddenError
    return ctx

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Rate limiting configuration for HSYNC Server.

This module provides rate limiting functionality using slowapi to protect
the server from abuse and ensure fair usage across all clients.

Default limits (configurable via environment variables):
- HSYNC_RATE_LIMIT_DEFAULT: 500/minute per IP (general API)
- HSYNC_RATE_LIMIT_UPLOAD: 200/minute per IP (file uploads)
- HSYNC_RATE_LIMIT_DOWNLOAD: 1000/minute per IP (file downloads)
- HSYNC_RATE_LIMIT_WS_MESSAGES: 10/second per connection (WebSocket events)
WS connection admission itself is bounded by HSYNC_WS_MAX_CONNECTIONS /
HSYNC_WS_MAX_CONNECTIONS_PER_IP (see config.py), not by slowapi.

Reverse-proxy handling:
- HSYNC_TRUSTED_PROXIES: comma-separated list of trusted reverse-proxy IPs.
  X-Forwarded-For is only honoured when the direct peer is one of these IPs;
  otherwise the header is ignored to prevent IP spoofing / rate-limit bypass.
  Default "127.0.0.1,::1" (a proxy on the same host); empty = no proxy
  trusted, always use the direct peer address. This is the only place the
  header is read: uvicorn's own proxy-header handling is off.

Format: "<number>/<period>" where period is: second, minute, hour, day
Examples: "100/minute", "1000/hour", "10/second"
"""

import ipaddress
import re
import threading
from functools import lru_cache

from fastapi import Request
from hsync_common.net import normalize_peer_ip
from hsync_common.ratelimit import TokenBucket as _SharedTokenBucket
from hsync_common.ratelimit import TokenBucketLimiter
from loguru import logger as log
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.responses import JSONResponse

from hsync_server.config import (
    get_rate_limit_admin,
    get_rate_limit_auth,
    get_rate_limit_bucket_probe,
    get_rate_limit_default,
    get_rate_limit_delta,
    get_rate_limit_download,
    get_rate_limit_upload,
    get_rate_limit_ws_messages,
    get_trusted_proxies,
)

# -----------------------------------------------------------------------------
# Rate Limit Configuration (from Settings / environment variables)
# -----------------------------------------------------------------------------

# Standard rate limit for general endpoints (list, delete, bucket operations)
RATE_LIMIT_DEFAULT: str = get_rate_limit_default()

# Rate limit for upload endpoints (more restrictive due to resource usage)
RATE_LIMIT_UPLOAD: str = get_rate_limit_upload()

# Rate limit for download endpoints (more permissive for high-traffic systems)
RATE_LIMIT_DOWNLOAD: str = get_rate_limit_download()

# Rate limit for admin endpoints (account/key management — stricter than default)
RATE_LIMIT_ADMIN: str = get_rate_limit_admin()

# Rate limit for delta transfer endpoints (signature/matching is CPU-bound)
RATE_LIMIT_DELTA: str = get_rate_limit_delta()

# Trusted reverse-proxy IPs allowed to set X-Forwarded-For. Empty by default so
# the header is ignored unless the deployment explicitly opts in.
TRUSTED_PROXIES: frozenset[str] = get_trusted_proxies()


def _rightmost_untrusted_hop(forwarded_for: str, trusted: frozenset[str]) -> str | None:
    """Return the closest client IP that was not added by a trusted proxy.

    Reverse proxies append the peer they saw, so the rightmost entries are the
    most trustworthy. Walking right-to-left and skipping trusted proxies avoids
    trusting a client-supplied prefix (``X-Forwarded-For: 1.2.3.4`` forwarded
    verbatim by ``$proxy_add_x_forwarded_for``). A malformed chain is ignored
    entirely rather than used as a rate-limit key.
    """
    hops = [hop.strip() for hop in forwarded_for.split(",") if hop.strip()]
    for hop in reversed(hops):
        if hop in trusted:
            continue
        try:
            ipaddress.ip_address(hop)
        except ValueError:
            return None
        return hop
    return None


# An IPv6 end site is normally delegated at least a /64, so one subscriber can
# rotate through 2**64 source addresses. Per-address budgets would then never
# bind; the /64 is the smallest unit an attacker cannot multiply for free.
IPV6_BUDGET_PREFIX = 64


# Distinct client addresses whose budget key is remembered. The key is a pure
# function of the address, and parsing it with ``ipaddress`` was the dearest
# step of the per-request gate (~5 µs IPv4, ~30 µs IPv6); a scan from more
# addresses than this only evicts, it cannot grow the cache.
_BUDGET_KEY_CACHE_SIZE = 4096


@lru_cache(maxsize=_BUDGET_KEY_CACHE_SIZE)
def client_budget_key(address: str) -> str:
    """The key per-client budgets are charged to: the address, or its IPv6 /64.

    IPv4 (including an IPv4-mapped IPv6 peer, normalized first) is keyed per
    address; IPv6 per /64 network. A value that is not an IP (``"unknown"``, a
    test hostname) passes through unchanged.
    """
    normalized = normalize_peer_ip(address)
    try:
        parsed = ipaddress.ip_address(normalized.split("%", 1)[0])
    except ValueError:
        return normalized
    if parsed.version == 6:
        return str(ipaddress.ip_network(f"{parsed}/{IPV6_BUDGET_PREFIX}", strict=False))
    return normalized


def resolve_client_address(peer: str | None, forwarded_for: str | None) -> str:
    """The client's own address (``"unknown"`` without a peer).

    ``X-Forwarded-For`` is consulted only when the direct peer is a configured
    trusted proxy, and its rightmost untrusted hop is used. A dual-stack
    listener's IPv4-mapped peer (``::ffff:a.b.c.d``) is normalized to the plain
    form. Used where the exact address matters (the admin network allowlist);
    budgets use :func:`resolve_client_ip`.
    """
    if peer and peer in TRUSTED_PROXIES and forwarded_for:
        hop = _rightmost_untrusted_hop(forwarded_for, TRUSTED_PROXIES)
        if hop is not None:
            return normalize_peer_ip(hop)
    return normalize_peer_ip(peer or "unknown")


def resolve_client_ip(peer: str | None, forwarded_for: str | None) -> str:
    """The budget key of a client when there is no Starlette ``Request`` (WebSocket).

    :func:`resolve_client_address` mapped through :func:`client_budget_key`, so
    every per-client budget (rate limits, WebSocket and in-flight slots, token
    verifications) charges an IPv6 /64 as one client.
    """
    return client_budget_key(resolve_client_address(peer, forwarded_for))


def get_request_address(request: Request) -> str:
    """:func:`resolve_client_address` for an HTTP request."""
    client_host = request.client.host if request.client else None
    return resolve_client_address(
        client_host or get_remote_address(request), request.headers.get("X-Forwarded-For")
    )


def get_client_ip(request: Request) -> str:
    """
    Extract the client's budget key from a request.

    X-Forwarded-For is only honoured when the request arrives directly from a
    trusted reverse proxy (HSYNC_TRUSTED_PROXIES); otherwise an attacker could
    spoof the header to bypass rate limiting. Falls back to the direct peer
    address in all other cases.

    Args:
        request: The incoming FastAPI request.

    Returns:
        The client's budget key (:func:`client_budget_key`): the IPv4 address
        or the IPv6 /64 network.
    """
    return client_budget_key(get_request_address(request))


limiter = Limiter(
    key_func=get_client_ip,
    default_limits=[RATE_LIMIT_DEFAULT],
    headers_enabled=True,  # Add rate limit headers to responses
)


async def rate_limit_exceeded_handler(request: Request, exc: Exception) -> JSONResponse:
    """
    Custom handler for rate limit exceeded errors.

    Returns a JSON response with details about the rate limit
    and when the client can retry.

    Args:
        request: The incoming request that exceeded the limit.
        exc: The rate limit exception with limit details.

    Returns:
        JSON response with 429 status code.
    """
    # Type check to ensure we have RateLimitExceeded
    if not isinstance(exc, RateLimitExceeded):
        return JSONResponse(
            status_code=500,
            content={"error": "Internal server error"},
        )

    log.warning(f"Rate limit exceeded for {get_client_ip(request)}: {exc.detail}")
    return JSONResponse(
        status_code=429,
        content={
            "error": "Rate limit exceeded",
            "detail": str(exc.detail),
            "retry_after": getattr(exc, "retry_after", 60),
        },
        headers={
            "Retry-After": str(getattr(exc, "retry_after", 60)),
        },
    )


log.info(
    f"Rate limits configured: default={RATE_LIMIT_DEFAULT}, "
    f"upload={RATE_LIMIT_UPLOAD}, download={RATE_LIMIT_DOWNLOAD}"
)


# -----------------------------------------------------------------------------
# WebSocket Message Rate Limiting (Token Bucket)
# -----------------------------------------------------------------------------

# Rate limit for WebSocket event messages per connection
# Accepted periods: second, minute, hour, day.
WS_MESSAGES_DEFAULT: str = get_rate_limit_ws_messages()

_WS_RATE_PATTERN = re.compile(r"^(\d+)/(second|minute|hour|day)$")

# Precomputed period multipliers (tokens/second) for _parse_ws_rate: built once
# at import instead of re-allocating the dict on every WS connection.
_WS_RATE_MULTIPLIERS: dict[str, float] = {
    "second": 1.0,
    "minute": 1.0 / 60,
    "hour": 1.0 / 3600,
    "day": 1.0 / 86400,
}


def _parse_ws_rate(rate_str: str) -> tuple[float, int]:
    """
    Parse a rate string like "10/second" into (tokens_per_second, burst).

    Burst is set to 2x the rate per second to allow short spikes.

    Args:
        rate_str: Rate string in format "<number>/<period>".

    Returns:
        Tuple of (tokens_per_second, burst_capacity).
    """
    match = _WS_RATE_PATTERN.match(rate_str)
    if not match:
        log.warning(f"Invalid WS rate limit format: {rate_str}, using default")
        return 10.0, 20

    amount = float(match.group(1))
    period = match.group(2)

    rate = amount * _WS_RATE_MULTIPLIERS[period]
    burst = max(
        int(amount * 2 * _WS_RATE_MULTIPLIERS[period]), 2
    )  # at least 2 for heartbeat safety
    return rate, burst


class TokenBucket(_SharedTokenBucket):
    """WebSocket message bucket: ``rate`` tokens/s with a ``burst`` capacity.

    Thin policy wrapper over :class:`hsync_common.ratelimit.TokenBucket`, so the
    lazy refill/consume algorithm has a single definition. Each message event
    consumes one token; when the bucket is empty, messages are dropped.
    """

    def __init__(self, rate: float, burst: int):
        super().__init__(capacity=float(burst), refill=float(rate), window=1.0)

    # Read-only view of the underlying bucket, kept for tests/benchmark tooling
    # that assert on the policy and the current token level.
    @property
    def rate(self) -> float:
        return self._rate

    @property
    def burst(self) -> float:
        return self._capacity

    @property
    def tokens(self) -> float:
        return self._tokens

    @property
    def last_refill(self) -> float:
        return self._stamp


def create_ws_message_bucket() -> TokenBucket:
    """Create a TokenBucket for WebSocket message rate limiting."""
    rate, burst = _parse_ws_rate(WS_MESSAGES_DEFAULT)
    log.debug(f"WS message rate: {rate:.2f}/s (burst: {burst})")
    return TokenBucket(rate=rate, burst=burst)


log.info(f"WS message rate limit configured: {WS_MESSAGES_DEFAULT}")


# -----------------------------------------------------------------------------
# Failed token verification budget per client network
# -----------------------------------------------------------------------------

_RATE_PERIOD_S: dict[str, float] = {"second": 1.0, "minute": 60.0, "hour": 3600.0, "day": 86400.0}

# Tracked client keys; past it the least-recently-charged key is evicted, so a
# scan from many networks cannot grow the registry without bound.
_AUTH_MAX_KEYS = 10_000

# A site or a hosting customer commonly holds a /48 (65,536 /64s), so the
# per-/64 budget alone multiplies by the prefixes an attacker rotates through.
# Every IPv6 /64 is also charged to its /48, which may spend this many /64
# budgets in total: a LAN of several networks is served, a rotation is not.
IPV6_AGGREGATE_PREFIX = 48
IPV6_AGGREGATE_BUDGETS = 16


class AuthAttemptLimiter:
    """Per-client budget of failed token verifications.

    Every entry point (REST dependency, pre-body gate, WS handshake) charges a
    failed verification with :meth:`charge`, or answers it 429 once
    :meth:`exhausted`, so a client network probing tokens is slowed down, while
    the valid requests of a working client neither cost nor wait. The burst equals the
    configured count, so a NAT of clients with one misconfigured member is not
    locked out by a handful of mistakes. Verifications run on worker threads,
    hence the lock around the shared map.
    """

    def __init__(self, rate: str) -> None:
        count, period = rate.split("/", 1)
        self._count = int(count)
        self._period_s = _RATE_PERIOD_S[period]
        self._lock = threading.Lock()
        self._limiter = self._new_limiter(self._count)
        self._aggregate = self._new_limiter(self._count * IPV6_AGGREGATE_BUDGETS)

    def _new_limiter(self, count: int) -> TokenBucketLimiter | None:
        if count <= 0:
            return None
        return TokenBucketLimiter(count, count, self._period_s, max_keys=_AUTH_MAX_KEYS)

    def exhausted(self, key: str) -> bool:
        """True when *key* (or its IPv6 /48) has no failed verification left."""
        if self._limiter is None or self._aggregate is None:
            return False
        aggregate = _ipv6_aggregate_key(key)
        with self._lock:
            if not self._limiter.has_tokens(key):
                return True
            return aggregate is not None and not self._aggregate.has_tokens(aggregate)

    def charge(self, key: str) -> None:
        """Charge one failed verification to *key* and its IPv6 /48."""
        if self._limiter is None or self._aggregate is None:
            return
        aggregate = _ipv6_aggregate_key(key)
        with self._lock:
            # A failure the /64 no longer has budget for never drains the /48
            # shared with the neighbouring networks.
            if self._limiter.allow(key) and aggregate is not None:
                self._aggregate.allow(aggregate)

    def retry_after(self, key: str) -> int:
        """Seconds until *key* may verify again (>= 1)."""
        if self._limiter is None or self._aggregate is None:
            return 1
        aggregate = _ipv6_aggregate_key(key)
        with self._lock:
            wait = self._limiter.retry_after(key)
            if aggregate is not None:
                wait = max(wait, self._aggregate.retry_after(aggregate))
            return max(1, wait)

    def reset(self) -> None:
        """Forget every budget (tests)."""
        with self._lock:
            self._limiter = self._new_limiter(self._count)
            self._aggregate = self._new_limiter(self._count * IPV6_AGGREGATE_BUDGETS)


def _ipv6_aggregate_key(key: str) -> str | None:
    """The IPv6 /48 a ``client_budget_key`` belongs to (None for IPv4 or non-IP keys)."""
    try:
        network = ipaddress.ip_network(key, strict=False)
    except ValueError:
        return None
    if network.version != 6 or network.prefixlen < IPV6_AGGREGATE_PREFIX:
        return None
    return str(network.supernet(new_prefix=IPV6_AGGREGATE_PREFIX))


auth_attempt_limiter = AuthAttemptLimiter(get_rate_limit_auth())


class BucketProbeLimiter:
    """Per-account budget of bucket names refused because another account holds them.

    Bucket names are global: creating one (``POST /buckets`` or the upload
    auto-create) necessarily tells the caller a name is taken, while every
    other route answers 404 for a missing and a foreign bucket alike. A free
    name costs the caller a bucket of its quota, a taken one costs nothing, so
    without this budget an account could test any number of names. Only a
    refusal is charged: the caller's own buckets never are. Keyed by account
    id, not address: probing needs a valid token anyway.
    """

    def __init__(self, rate: str) -> None:
        count, period = rate.split("/", 1)
        self._count = int(count)
        self._period_s = _RATE_PERIOD_S[period]
        self._lock = threading.Lock()
        self._limiter = self._new_limiter()

    def _new_limiter(self) -> TokenBucketLimiter | None:
        if self._count <= 0:
            return None
        return TokenBucketLimiter(self._count, self._count, self._period_s, max_keys=_AUTH_MAX_KEYS)

    def exhausted(self, account_id: str) -> bool:
        """True when *account_id* has no refused name left."""
        if self._limiter is None:
            return False
        with self._lock:
            return not self._limiter.has_tokens(account_id)

    def charge(self, account_id: str) -> None:
        """Charge one refused name to *account_id*."""
        if self._limiter is None:
            return
        with self._lock:
            self._limiter.allow(account_id)

    def retry_after(self, account_id: str) -> int:
        """Seconds until *account_id* may create a bucket again (>= 1)."""
        if self._limiter is None:
            return 1
        with self._lock:
            return max(1, self._limiter.retry_after(account_id))

    def reset(self) -> None:
        """Forget every budget (tests)."""
        with self._lock:
            self._limiter = self._new_limiter()


bucket_probe_limiter = BucketProbeLimiter(get_rate_limit_bucket_probe())

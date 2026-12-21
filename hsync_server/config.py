# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Configuration module for HSYNC Server.

This module uses pydantic-settings for type-safe configuration management.
All configuration values are loaded from environment variables with sensible
defaults. Environment variables can be set via dev.env or prod.env files.
"""

import ipaddress
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Final, Literal

from hsync_common.constants import DELTA_TOKEN_TTL, SERVER_DEFAULT_PORT
from hsync_common.defaults import MIN_FREE_DISK_SPACE_DEFAULT
from hsync_common.env import load_env_file as _load_env_file
from hsync_common.format import parse_size
from hsync_common.models.folder import (
    server_auth_db_path,
    server_state_db_path,
    state_db_override,
)
from hsync_common.models.tombstone import TOMBSTONE_TTL_DAYS_DEFAULT
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from hsync_server.constants import DEFAULT_BIND_ADDRESS

# =============================================================================
# Constants
# =============================================================================

# Valid log levels (Python standard logging levels)
VALID_LOG_LEVELS: Final[tuple[str, ...]] = (
    "debug",
    "info",
    "warning",
    "error",
    "critical",
)

# Valid log output formats
VALID_LOG_FORMATS: Final[tuple[str, ...]] = ("text", "json")

# Application root path - resolved absolute path to the project directory
_HSYNC_PATH: str = str(Path(__file__).parent.parent.resolve())

# Data directories default to the repository root only in a source checkout
# (``run.sh``/Poetry). Anywhere else ``_HSYNC_PATH`` is not a place for data: a
# frozen build (deb/rpm package or standalone binary) unpacks into a read-only
# ``_internal`` directory, and a wheel install lands in ``site-packages``. Those
# default to the CWD (relative roots are canonicalised by
# ``resolve_storage_paths``); packaged installs override it with the absolute
# paths of their conffile.
_FROZEN: bool = bool(getattr(sys, "frozen", False))


def _default_storage_root(package_parent: str, frozen: bool) -> str:
    """Return the repository root for a source checkout, else ``"."`` (the CWD)."""
    if not frozen and (Path(package_parent) / "pyproject.toml").is_file():
        return package_parent
    return "."


_STORAGE_ROOT: str = _default_storage_root(_HSYNC_PATH, _FROZEN)

# Headroom added to ``max_upload_size`` when deriving the request-body cap:
# multipart boundaries and the small text parts (metadata, vclock, cid) share
# the same HTTP body as the file, so the cap must exceed the largest legal file.
MAX_REQUEST_BODY_OVERHEAD: Final[int] = 64 * 1024 * 1024  # 64 MiB


# =============================================================================
# Environment File Loading
# =============================================================================


def load_env_file(file_path: str) -> None:
    """Load env vars from a file and clear the server settings cache.

    Thin wrapper around :func:`hsync_common.env.load_env_file` that binds
    the local cache invalidation callback.
    """
    _load_env_file(file_path, on_loaded=get_settings.cache_clear)


# =============================================================================
# Pydantic Settings
# =============================================================================


class Settings(BaseSettings):
    """
    Server configuration using pydantic-settings.

    All settings are loaded from environment variables with HSYNC_ prefix.
    """

    model_config = SettingsConfigDict(
        env_prefix="HSYNC_",
        env_file_encoding="utf-8",
        populate_by_name=True,
    )

    # Server Configuration
    port: int = Field(default=SERVER_DEFAULT_PORT, ge=1, le=65535, description="Server port")
    host: str = Field(
        default=DEFAULT_BIND_ADDRESS,
        description=(
            "Bind address for HTTP/WS. Loopback by default: serving on a "
            "routable interface is an explicit decision (--host overrides it)."
        ),
    )
    allow_plaintext: bool = Field(
        default=False,
        description=(
            "Serve HTTP/WS without TLS on a non-loopback address. Explicit "
            "opt-in for a backend behind a TLS terminator: the API key and "
            "payload then travel unencrypted on the network."
        ),
    )
    tz: str = Field(default="UTC", description="Timezone in IANA format")
    log_level: Literal["debug", "info", "warning", "error", "critical"] = Field(
        default="info", description="Log level"
    )
    log_format: Literal["text", "json"] = Field(default="text", description="Log output format")
    log_file: str = Field(default="", description="Optional log file path")
    # HSYNC_LOG_ROTATION/RETENTION/COMPRESSION are read from the environment by
    # hsync_common.logger.get_rotation_config, not through these settings.

    # Authentication
    admin_key: SecretStr | None = Field(
        default=None,
        description="Secret for the built-in admin account (64 hex chars). "
        "If absent, the server generates one and prints it once at startup.",
    )

    # Upload Limits
    max_upload_size: int = Field(
        default=10 * 1024 * 1024 * 1024,  # 10GB
        ge=0,
        description="Maximum file upload size in bytes",
    )
    max_request_body_size: int = Field(
        default=0,
        ge=0,
        description=(
            "Hard cap in bytes on any HTTP request body, enforced before the "
            "body is buffered (0 = derive from max_upload_size)"
        ),
    )
    max_metadata_request_body_size: int = Field(
        default=1 * 1024 * 1024,
        ge=0,
        description=(
            "Hard cap in bytes on a request body that is not a multipart "
            "transfer (JSON metadata, form fields). Enforced at the ASGI "
            "receive boundary, so a metadata route cannot be made to spool a "
            "large body before authentication (0 = use max_request_body_size)"
        ),
    )
    max_in_flight_bodies: int = Field(
        default=64,
        ge=0,
        description=(
            "Maximum number of multipart transfer bodies (upload, delta apply) "
            "received concurrently by the process; excess requests are refused "
            "with 503 (0 = unlimited). Sized above the client's own transfer "
            "concurrency so a legitimate sync never trips it"
        ),
    )
    max_in_flight_bodies_per_ip: int = Field(
        default=32,
        ge=0,
        description=(
            "Per-client-IP share of max_in_flight_bodies, so one source cannot "
            "consume the whole budget (0 = unlimited). Kept above the client's "
            "maximum transfer concurrency for the same reason"
        ),
    )
    max_concurrent_kdf: int = Field(
        default=1,
        ge=1,
        description=(
            "Concurrent scrypt verifications allowed process-wide. Each one "
            "allocates ~128 MB at the production parameters, so the default of "
            "1 bounds the memory a burst of authentication attempts can pin"
        ),
    )
    max_concurrent_downloads: int = Field(
        default=64,
        ge=0,
        description=(
            "Concurrent download streams served by the process; each pins a "
            "descriptor and a reader, so the cap bounds both (0 = unlimited)"
        ),
    )
    body_stall_timeout_seconds: float = Field(
        default=120,
        description=(
            "Seconds without a body byte before a request body receive is "
            "abandoned with 408 (0 disables the deadline)"
        ),
    )
    preauth_kdf_wait_seconds: float = Field(
        default=2,
        description=(
            "Longest the pre-body gate waits for a free scrypt slot before "
            "answering 503, in seconds (0 refuses immediately)"
        ),
    )
    max_buckets_per_account: int = Field(
        default=100,
        ge=0,
        description=("Maximum number of buckets a single account may own (0 = unlimited)"),
    )
    max_storage_per_account: int = Field(
        default=0,
        description=(
            "Bytes the buckets an account owns may hold in total, as a size with a "
            "unit such as '50GB' (0 = unlimited)"
        ),
    )

    # Storage Configuration
    # Named ``buckets`` so the env prefix yields the documented ``HSYNC_BUCKETS``.
    buckets: str = Field(
        default=f"{_STORAGE_ROOT}/buckets",
        description="Path to buckets storage directory",
    )
    state_dir: str = Field(
        default=f"{_STORAGE_ROOT}/state",
        description="Directory for the installation causal-state database (state DB)",
    )

    # CORS Configuration
    cors_enabled: bool = Field(default=False, description="Enable CORS middleware")
    cors_origins: str = Field(default="", description="Comma-separated allowed origins")

    # Compression Configuration
    compression_enabled: bool = Field(
        default=True, description="Enable zstd compression for file transfers"
    )

    # Delta Transfer Configuration
    delta_enabled: bool = Field(
        default=True, description="Enable rsync-style delta transfer endpoints"
    )
    delta_token_ttl: int = Field(
        default=DELTA_TOKEN_TTL,
        ge=30,
        description="Seconds a literal-payload download token stays valid",
    )
    rate_limit_delta: str = Field(
        default="100/minute",
        description="Rate limit for delta transfer endpoints",
    )

    # SSL/TLS Configuration
    ssl_enabled: bool = Field(default=False, description="Enable HTTPS/WSS")
    ssl_certfile: str = Field(default="", description="Path to SSL certificate file")
    ssl_keyfile: str = Field(default="", description="Path to SSL private key file")
    ssl_cert_dir: str = Field(
        default=f"{_STORAGE_ROOT}/certs",
        description="Directory for auto-generated certificates",
    )

    # Disk Space Configuration
    min_free_disk_space: int = Field(
        default=MIN_FREE_DISK_SPACE_DEFAULT,
        ge=0,
        description=(
            "Minimum free disk space in bytes before accepting uploads; "
            "HSYNC_MIN_FREE_DISK_SPACE also accepts a size string such as "
            "'500MB' (0 = disabled)"
        ),
    )

    # Rate Limiting Configuration
    rate_limit_default: str = Field(
        default="500/minute",
        description="Default API rate limit for general endpoints",
    )
    rate_limit_upload: str = Field(
        default="200/minute",
        description="Rate limit for upload endpoints",
    )
    rate_limit_download: str = Field(
        default="1000/minute",
        description="Rate limit for download endpoints",
    )
    rate_limit_ws_messages: str = Field(
        default="10/second",
        description="Rate limit for WebSocket event messages per connection",
    )
    rate_limit_admin: str = Field(
        default="20/minute",
        description="Rate limit for admin account creation and key rotation",
    )
    rate_limit_auth: str = Field(
        default="30/minute",
        description=(
            "Full token verifications (scrypt) per client network; a cached valid "
            "token costs nothing"
        ),
    )
    admin_allowed_networks: str = Field(
        default="",
        description=(
            "Comma-separated CIDR networks allowed to call the admin API (empty = every network)"
        ),
    )
    trusted_proxies: str = Field(
        default="",
        description="Comma-separated trusted reverse-proxy IPs for X-Forwarded-For",
    )

    # WebSocket Configuration
    ws_heartbeat_interval: int = Field(
        default=30,
        ge=5,
        description="WebSocket heartbeat interval in seconds",
    )
    ws_heartbeat_timeout: int = Field(
        default=10,
        ge=3,
        description="WebSocket heartbeat timeout in seconds",
    )
    ws_auth_timeout: int = Field(
        default=10,
        ge=1,
        description="Seconds to wait for the WebSocket auth message before closing",
    )
    ws_max_connections: int = Field(
        default=1000,
        ge=1,
        description="Maximum number of concurrent WebSocket connections (all buckets)",
    )
    ws_max_connections_per_ip: int = Field(
        default=10,
        ge=1,
        description="Maximum number of concurrent WebSocket connections per client IP",
    )

    # Tombstone Configuration
    tombstone_ttl_days: int = Field(
        default=TOMBSTONE_TTL_DAYS_DEFAULT,
        ge=0,
        description="Days to retain deletion markers before garbage collection (0 = forever)",
    )

    # API Documentation
    enable_docs: bool = Field(
        default=False,
        description="Expose /docs (Swagger UI) and /redoc endpoints",
    )

    # Response disclosure
    expose_version_headers: bool = Field(
        default=False,
        description=(
            "Advertise X-Server-Version / X-Protocol-Version on responses. "
            "Off by default: an unauthenticated caller learns the exact build "
            "to target. Protocol enforcement keeps working either way."
        ),
    )

    # Development
    reload: bool = Field(
        default=False,
        description="Enable uvicorn auto-reload (development only)",
    )

    @field_validator("min_free_disk_space", mode="before")
    @classmethod
    def validate_min_free_disk_space(cls, v: object) -> int:
        """Accept a size string (``"500MB"``) or a plain byte count.

        The stored value is always bytes — the unit ``shutil.disk_usage``
        reports and ``ensure_disk_space`` compares. An empty value means
        "unset" and falls back to the shared default.
        """
        return _size_setting("HSYNC_MIN_FREE_DISK_SPACE", v, MIN_FREE_DISK_SPACE_DEFAULT)

    @field_validator("max_storage_per_account", mode="before")
    @classmethod
    def validate_max_storage_per_account(cls, v: object) -> int:
        """Same size grammar as ``HSYNC_MIN_FREE_DISK_SPACE``; empty means unlimited."""
        return _size_setting("HSYNC_MAX_STORAGE_PER_ACCOUNT", v, 0)

    @field_validator("rate_limit_auth", mode="after")
    @classmethod
    def validate_rate_limit_auth(cls, v: str) -> str:
        """Reject a malformed rate at load time instead of on the first login."""
        if not _RATE_RE.fullmatch(v.strip()):
            raise ValueError("HSYNC_RATE_LIMIT_AUTH: expected '<count>/<second|minute|hour|day>'")
        return v.strip()

    @field_validator("admin_allowed_networks", mode="after")
    @classmethod
    def validate_admin_allowed_networks(cls, v: str) -> str:
        """Every entry must be an IP network, so a typo never opens the API."""
        for item in _csv(v):
            try:
                ipaddress.ip_network(item, strict=False)
            except ValueError as exc:
                raise ValueError(f"HSYNC_ADMIN_ALLOWED_NETWORKS: {exc}") from exc
        return v

    @field_validator("host", mode="before")
    @classmethod
    def validate_host(cls, v: object) -> str:
        """Accept a bare bind address: no scheme, no path, not empty.

        ``HSYNC_HOST`` is handed to uvicorn as ``host``; a URL or a value with
        a path would fail later with an opaque bind error, and an empty value
        would bind nothing predictable.
        """
        text = str(v).strip() if v is not None else ""
        if not text:
            raise ValueError("HSYNC_HOST: expected a bind address such as 127.0.0.1 or 0.0.0.0")
        if "://" in text or "/" in text:
            raise ValueError(
                "HSYNC_HOST: expected a bare address without a scheme or path "
                "(set the port with HSYNC_PORT)"
            )
        return text

    @field_validator("log_level", mode="before")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        """Normalize log level to lowercase."""
        if isinstance(v, str):
            return v.lower()
        return v

    @field_validator("log_format", mode="before")
    @classmethod
    def validate_log_format(cls, v: str) -> str:
        """Normalize log format, falling back to text for unknown values."""
        if isinstance(v, str):
            lowered = v.lower()
            return lowered if lowered in VALID_LOG_FORMATS else "text"
        return v

    @field_validator("tz", mode="after")
    @classmethod
    def validate_tz(cls, v: str) -> str:
        """Validate the IANA timezone name, failing fast on typos."""
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(v)
        except ZoneInfoNotFoundError as e:
            raise ValueError(f"HSYNC_TZ '{v}' is not a valid IANA timezone name") from e
        return v

    @field_validator("buckets", "state_dir", mode="after")
    @classmethod
    def resolve_storage_paths(cls, v: str) -> str:
        """Return storage paths in absolute, resolved form.

        Every bucket-relative computation (listing relativisation, version/
        tombstone stores, upload arbitration) compares paths under these
        roots. A relative config value (e.g. ``./buckets``) would otherwise
        make some comparisons fail and leak absolute paths onto the wire, so
        the root is canonicalised once at config time.
        """
        return str(Path(v).resolve())

    @field_validator("admin_key", mode="after")
    @classmethod
    def validate_admin_key(cls, v: SecretStr | None) -> SecretStr | None:
        """Reject malformed admin keys at config load time."""
        if v is None:
            return None
        raw = v.get_secret_value()
        if not raw:
            return None
        import re

        if not re.fullmatch(r"[0-9a-f]{64}", raw):
            raise ValueError(
                "HSYNC_ADMIN_KEY must be exactly 64 lowercase hex characters. "
                "Generate one with: openssl rand -hex 32"
            )
        return v

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS origins into a list."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def trusted_proxies_set(self) -> frozenset[str]:
        """Parse comma-separated trusted reverse-proxy IPs into a set."""
        return frozenset(_csv(self.trusted_proxies))

    @property
    def admin_networks(self) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
        """Parsed ``admin_allowed_networks`` (empty tuple = no restriction)."""
        return tuple(
            ipaddress.ip_network(item, strict=False) for item in _csv(self.admin_allowed_networks)
        )


_RATE_RE = re.compile(r"^\d+/(second|minute|hour|day)$")


def _csv(value: str) -> list[str]:
    """Non-empty, stripped items of a comma-separated setting."""
    return [item.strip() for item in value.split(",") if item.strip()]


def _size_setting(name: str, v: object, empty_default: int) -> int:
    """Parse a byte-size setting: a size with an explicit unit, or ``0``.

    A non-zero value without a unit is rejected: ``500`` must not be read as
    500 bytes when the operator meant 500 MB.
    """
    if isinstance(v, bool):
        raise ValueError(f"{name}: expected a size such as '500MB'")
    if isinstance(v, int):
        return v
    text = str(v).strip()
    if not text:
        return empty_default
    try:
        return parse_size(text, require_unit=True)
    except ValueError as exc:
        raise ValueError(f"{name}: {exc}") from exc


@lru_cache
def get_settings() -> Settings:
    """
    Get cached settings instance.

    Uses LRU cache for performance. Call load_env_file() to reload
    settings after loading a new environment file.
    """
    # api_key (and other required fields) are sourced from environment
    # variables by pydantic-settings; the static checker cannot see this,
    # hence the explicit ignore for the "missing argument" false positive.
    return Settings()  # type: ignore[call-arg]


# =============================================================================
# Getter Functions (for late binding after env file loading)
# =============================================================================


def get_port() -> int:
    """Get server port from environment (late binding)."""
    return get_settings().port


def get_host() -> str:
    """Get the bind address from environment (late binding)."""
    return get_settings().host


def get_allow_plaintext() -> bool:
    """Whether cleartext on a non-loopback bind was explicitly allowed."""
    return get_settings().allow_plaintext


def get_log_level() -> str:
    """Get log level from environment (late binding)."""
    return get_settings().log_level


def get_log_format() -> str:
    """Get log output format from environment (late binding)."""
    return get_settings().log_format


def get_tz() -> str:
    """Get the configured IANA timezone (late binding)."""
    return get_settings().tz


def get_log_file() -> str:
    """Get optional log file path from environment (late binding)."""
    return get_settings().log_file


def get_admin_key() -> str | None:
    """Get the built-in admin secret from environment (late binding).

    Returns ``None`` if not set. Consumed only at first start.
    """
    settings = get_settings()
    if settings.admin_key is None:
        return None
    return settings.admin_key.get_secret_value()


def get_buckets_path() -> str:
    """Get buckets storage path from environment (late binding)."""
    return get_settings().buckets


def get_state_dir() -> str:
    """Get the installation state directory (late binding).

    Holds ``state DB`` (ADR-0025). Override with ``HSYNC_STATE_DIR``.
    """
    return get_settings().state_dir


def get_state_db_path(bucket: str) -> str:
    """Get the sync-state DB path for *bucket* (late binding, ADR-0025).

    With ``HSYNC_STATE_DB`` set, that single file is used for every bucket
    (tests/manual isolation). Otherwise one DB per bucket under
    ``<state_dir>/server/<bucket>.db``, so buckets never share a file.
    """
    override = state_db_override()
    if override is not None:
        return str(override)
    return str(server_state_db_path(bucket, Path(get_state_dir())))


def get_auth_db_path() -> str:
    """Get the global server auth DB path (never per bucket, never overridden)."""
    return str(server_auth_db_path(Path(get_state_dir())))


def get_rate_limit_default() -> str:
    """Get default API rate limit from environment (late binding)."""
    return get_settings().rate_limit_default


def get_rate_limit_upload() -> str:
    """Get upload endpoint rate limit from environment (late binding)."""
    return get_settings().rate_limit_upload


def get_rate_limit_download() -> str:
    """Get download endpoint rate limit from environment (late binding)."""
    return get_settings().rate_limit_download


def get_rate_limit_ws_messages() -> str:
    """Get WebSocket message rate limit from environment (late binding)."""
    return get_settings().rate_limit_ws_messages


def get_rate_limit_admin() -> str:
    """Get admin endpoint rate limit from environment (late binding)."""
    return get_settings().rate_limit_admin


def get_trusted_proxies() -> frozenset[str]:
    """Get trusted reverse-proxy IPs from environment (late binding)."""
    return get_settings().trusted_proxies_set


def get_max_upload_size() -> int:
    """Get maximum upload size in bytes from environment (late binding)."""
    return get_settings().max_upload_size


def get_max_buckets_per_account() -> int:
    """Maximum buckets a single account may own (0 = unlimited; late binding)."""
    return get_settings().max_buckets_per_account


def get_max_storage_per_account() -> int:
    """Bytes an account's owned buckets may hold in total (0 = unlimited; late binding)."""
    return get_settings().max_storage_per_account


def get_rate_limit_auth() -> str:
    """Full token verifications allowed per client network (late binding)."""
    return get_settings().rate_limit_auth


def get_admin_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Networks allowed to call the admin API; empty = unrestricted (late binding)."""
    return get_settings().admin_networks


def get_max_request_body_size() -> int:
    """Get the effective hard cap on HTTP request bodies in bytes (late binding).

    An explicit ``HSYNC_MAX_REQUEST_BODY_SIZE`` always wins; otherwise the cap
    is ``max_upload_size`` plus multipart headroom, so a legal upload at the
    size limit still fits. ``0`` disables the cap (both settings unlimited).
    """
    settings = get_settings()
    if settings.max_request_body_size > 0:
        return settings.max_request_body_size
    if settings.max_upload_size > 0:
        return settings.max_upload_size + MAX_REQUEST_BODY_OVERHEAD
    return 0


def get_max_metadata_request_body_size() -> int:
    """Cap on a non-multipart request body in bytes (late binding).

    ``0`` means "no separate cap": the multipart cap applies to every body.
    """
    return get_settings().max_metadata_request_body_size


def get_max_in_flight_bodies() -> int:
    """Concurrent multipart transfer bodies allowed process-wide (0 = unlimited)."""
    return get_settings().max_in_flight_bodies


def get_max_in_flight_bodies_per_ip() -> int:
    """Per-client-IP share of the in-flight transfer budget (0 = unlimited)."""
    return get_settings().max_in_flight_bodies_per_ip


def get_max_concurrent_kdf() -> int:
    """Concurrent scrypt verifications allowed process-wide."""
    return get_settings().max_concurrent_kdf


def get_max_concurrent_downloads() -> int:
    """Concurrent download streams allowed process-wide (0 = unlimited)."""
    return get_settings().max_concurrent_downloads


def get_body_stall_timeout_seconds() -> float:
    """Seconds without progress before a body receive is abandoned (0 = off)."""
    return max(0.0, get_settings().body_stall_timeout_seconds)


def get_preauth_kdf_wait_seconds() -> float:
    """Longest the pre-body gate waits for a scrypt slot (0 = refuse at once)."""
    return max(0.0, get_settings().preauth_kdf_wait_seconds)


def get_cors_enabled() -> bool:
    """Get CORS enabled flag from environment (late binding)."""
    return get_settings().cors_enabled


def get_cors_origins() -> list[str]:
    """Get parsed CORS origins list from environment (late binding)."""
    return get_settings().cors_origins_list


def get_ssl_enabled() -> bool:
    """Get SSL enabled flag from environment (late binding)."""
    return get_settings().ssl_enabled


def get_ssl_certfile() -> str:
    """Get SSL certificate file path from environment (late binding)."""
    return get_settings().ssl_certfile


def get_ssl_keyfile() -> str:
    """Get SSL key file path from environment (late binding)."""
    return get_settings().ssl_keyfile


def get_ssl_cert_dir() -> str:
    """Get SSL certificate directory from environment (late binding)."""
    return get_settings().ssl_cert_dir


def get_compression_enabled() -> bool:
    """Get compression enabled flag from environment (late binding)."""
    return get_settings().compression_enabled


def get_delta_enabled() -> bool:
    """Get delta transfer enabled flag from environment (late binding)."""
    return get_settings().delta_enabled


def get_delta_token_ttl() -> int:
    """Get literal-payload token TTL in seconds from environment (late binding)."""
    return get_settings().delta_token_ttl


def get_rate_limit_delta() -> str:
    """Get delta endpoint rate limit from environment (late binding)."""
    return get_settings().rate_limit_delta


def get_ws_heartbeat_interval() -> int:
    """Get WebSocket heartbeat interval in seconds (late binding)."""
    return get_settings().ws_heartbeat_interval


def get_ws_heartbeat_timeout() -> int:
    """Get WebSocket heartbeat timeout in seconds (late binding)."""
    return get_settings().ws_heartbeat_timeout


def get_ws_auth_timeout() -> int:
    """Get WebSocket authentication timeout in seconds (late binding)."""
    return get_settings().ws_auth_timeout


def get_ws_max_connections() -> int:
    """Get the global WebSocket connection cap (late binding)."""
    return get_settings().ws_max_connections


def get_ws_max_connections_per_ip() -> int:
    """Get the per-IP WebSocket connection cap (late binding)."""
    return get_settings().ws_max_connections_per_ip


def get_reload() -> bool:
    """Get uvicorn auto-reload flag (late binding)."""
    return get_settings().reload


def get_expose_version_headers() -> bool:
    """Get the response version-header disclosure flag (late binding)."""
    return get_settings().expose_version_headers


def get_tombstone_ttl_days() -> int:
    """Get tombstone retention window in days from environment (late binding)."""
    return get_settings().tombstone_ttl_days

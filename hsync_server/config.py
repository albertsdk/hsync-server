# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Configuration module for HSYNC Server.

This module uses pydantic-settings for type-safe configuration management.
Each value comes from the first of: the environment (an env-file is loaded into
it), the settings changed from the web console (``<state_dir>/settings.json``,
see :mod:`hsync_server.settings_overrides`), the default.
"""

import ipaddress
import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Literal

from hsync_common.constants import DELTA_TOKEN_TTL, SERVER_DEFAULT_PORT
from hsync_common.defaults import HISTORY_RETENTION_DAYS_DEFAULT, MIN_FREE_DISK_SPACE_DEFAULT
from hsync_common.env import describe_settings_error as _describe_settings_error
from hsync_common.env import load_env_file as _load_env_file
from hsync_common.format import parse_size
from hsync_common.hashing import is_lower_hex
from hsync_common.models.folder import (
    server_auth_db_path,
    server_state_db_path,
    state_db_override,
)
from hsync_common.models.tombstone import TOMBSTONE_TTL_DAYS_DEFAULT
from hsync_common.text import split_csv
from limits import parse_many
from pydantic import Field, SecretStr, ValidationInfo, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from hsync_server.constants import DEFAULT_BIND_ADDRESS
from hsync_server.settings_overrides import CATALOGUE, SETTINGS_FILE_NAME, read_overrides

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
# Settings changed from the web console
# =============================================================================

ENV_PREFIX: Final[str] = "HSYNC_"


def env_name(field: str) -> str:
    """The environment variable of a ``Settings`` field (``max_upload_size`` ->
    ``HSYNC_MAX_UPLOAD_SIZE``)."""
    return f"{ENV_PREFIX}{field}".upper()


def environment_value(name: str) -> str | None:
    """The value of environment variable *name*, matched case-insensitively.

    pydantic-settings reads ``HSYNC_*`` variables case-insensitively, so a
    setting counts as set by the environment under any spelling.
    """
    wanted = name.upper()
    for key, value in os.environ.items():
        if key.upper() == wanted:
            return value
    return None


def overrides_path() -> Path:
    """``<state_dir>/settings.json``, the file the console writes its changes to.

    Resolved from the environment, not from :func:`get_settings`, because the
    settings are built from this file: ``HSYNC_STATE_DIR`` is never read from it.
    """
    state_dir = environment_value(env_name("state_dir")) or f"{_STORAGE_ROOT}/state"
    return Path(state_dir).resolve() / SETTINGS_FILE_NAME


class _ConsoleOverridesSource(PydanticBaseSettingsSource):
    """The editable settings stored by the console, below the environment."""

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        # Unused: __call__ returns the whole mapping at once.
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        stored = read_overrides(overrides_path())
        return {
            field: stored[env_name(field)]
            for field, spec in CATALOGUE.items()
            if spec.editable and env_name(field) in stored
        }


# =============================================================================
# Pydantic Settings
# =============================================================================


class Settings(BaseSettings):
    """
    Server configuration using pydantic-settings.

    Values come from ``HSYNC_*`` environment variables, then from the settings
    the console changed, then from the defaults.
    """

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_file_encoding="utf-8",
        populate_by_name=True,
        # The input of a rejected admin key is the key itself.
        hide_input_in_errors=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Environment first, then the console's changes, then the defaults."""
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            _ConsoleOverridesSource(settings_cls),
            file_secret_settings,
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
            "Maximum number of transfer bodies (multipart upload and delta apply, "
            "delta signature batches) "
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
        ge=0,
        allow_inf_nan=False,  # JSON cannot carry them to the console
        description=(
            "Seconds without a body byte before a request body receive is "
            "abandoned with 408 (0 disables the deadline)"
        ),
    )
    max_buckets_per_account: int = Field(
        default=100,
        ge=0,
        description=("Maximum number of buckets a single account may own (0 = unlimited)"),
    )
    max_storage_per_account: int = Field(
        default=0,
        ge=0,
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
    rate_limit_stream: str = Field(
        default="1200/minute",
        description="Rate limit for early-transfer session endpoints",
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
        description="Requests per client address to each admin endpoint, console included",
    )
    rate_limit_auth: str = Field(
        default="30/minute",
        description=(
            "Failed token verifications per client network before further "
            "attempts are refused; valid tokens cost nothing"
        ),
    )
    rate_limit_bucket_probe: str = Field(
        default="10/hour",
        description=(
            "Bucket names an account may be refused because another account "
            "holds them; past it every bucket creation from the account waits"
        ),
    )
    admin_allowed_networks: str = Field(
        default="",
        description=(
            "Comma-separated CIDR networks allowed to call the admin API (empty = every network)"
        ),
    )
    # Loopback by default: a reverse proxy on the same host is the common
    # deployment, and without trusting it every client would share its address
    # (the console's loopback-only default would then answer the whole network).
    trusted_proxies: str = Field(
        default="127.0.0.1,::1",
        description=(
            "Comma-separated trusted reverse-proxy IPs for X-Forwarded-For (empty = trust none)"
        ),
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

    # History store (ADR-0057)
    history_retention_days: int = Field(
        default=HISTORY_RETENTION_DAYS_DEFAULT,
        ge=0,
        description="Days to keep replaced and deleted file contents (0 = keep none)",
    )

    # API Documentation
    enable_docs: bool = Field(
        default=False,
        description="Expose /docs (Swagger UI) and /redoc endpoints",
    )

    # Web admin console (ADR-0067)
    webui_enabled: bool = Field(
        default=True,
        description=(
            "Serve the web admin console under /admin to HSYNC_ADMIN_ALLOWED_NETWORKS "
            "(loopback only when that list is empty)"
        ),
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
    update_check: bool = Field(
        default=False,
        description=(
            "Look up the newest hsync-server release on GitHub at startup and "
            "every 24 hours. Off by default: the lookup reveals this server's "
            "address to github.com. The console's button checks on demand either way."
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

    @field_validator(
        "rate_limit_auth", "rate_limit_bucket_probe", "rate_limit_ws_messages", mode="after"
    )
    @classmethod
    def validate_simple_rate(cls, v: str, info: ValidationInfo) -> str:
        """Reject a malformed rate at load time instead of on first use.

        A count of 0 means unlimited for the two failure budgets; for WebSocket
        messages it would drop every one, so it is refused.
        """
        if not _RATE_RE.fullmatch(v.strip()):
            raise ValueError(
                f"{env_name(str(info.field_name))}: expected "
                "'<count>/<second|minute|hour|day>', such as '30/minute'"
            )
        if info.field_name == "rate_limit_ws_messages" and int(v.strip().partition("/")[0]) == 0:
            raise ValueError(_zero_rate_message(info))
        return v.strip()

    @field_validator(
        "rate_limit_default",
        "rate_limit_upload",
        "rate_limit_download",
        "rate_limit_delta",
        "rate_limit_stream",
        "rate_limit_admin",
        mode="after",
    )
    @classmethod
    def validate_request_rate(cls, v: str, info: ValidationInfo) -> str:
        """Reject a rate the request limiter cannot parse, before it is first applied.

        The grammar is the limiter's: ``100/minute``, ``100 per minute``, several
        joined with ``;`` (``10/second;500/hour``). A count of 0 would refuse
        every request, so it is no way to say "unlimited".
        """
        try:
            limits = parse_many(v)
        except ValueError as exc:
            raise ValueError(
                f"{env_name(str(info.field_name))}: expected "
                "'<count>/<second|minute|hour|day>', such as '100/minute' "
                "(several separated by ';')"
            ) from exc
        if any(limit.amount == 0 for limit in limits):
            raise ValueError(_zero_rate_message(info))
        return v.strip()

    @field_validator("cors_origins", mode="after")
    @classmethod
    def validate_cors_origins(cls, v: str) -> str:
        """Every entry must be an origin as browsers send it.

        ``*`` would open the API to every page, and a path, a trailing slash or
        a missing scheme would silently never match.
        """
        for item in split_csv(v):
            if not _ORIGIN_RE.fullmatch(item):
                raise ValueError(
                    f"HSYNC_CORS_ORIGINS: '{item}' is not an origin: expected "
                    "'<scheme>://<host>[:<port>]' in lowercase, without a path or "
                    "wildcard, such as 'https://app.example.com'"
                )
        return v.strip()

    @field_validator("admin_allowed_networks", mode="after")
    @classmethod
    def validate_admin_allowed_networks(cls, v: str) -> str:
        """Every entry must be an IP network, so a typo never opens the API."""
        for item in split_csv(v):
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
        if not is_lower_hex(raw, 64):
            raise ValueError(
                "HSYNC_ADMIN_KEY must be exactly 64 lowercase hex characters. "
                "Generate one with: openssl rand -hex 32"
            )
        return v

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS origins into a list."""
        return split_csv(self.cors_origins)

    @property
    def trusted_proxies_set(self) -> frozenset[str]:
        """Parse comma-separated trusted reverse-proxy IPs into a set."""
        return frozenset(split_csv(self.trusted_proxies))

    @property
    def admin_networks(self) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
        """Parsed ``admin_allowed_networks`` (empty tuple = no restriction)."""
        return tuple(
            ipaddress.ip_network(item, strict=False)
            for item in split_csv(self.admin_allowed_networks)
        )


_ORIGIN_RE = re.compile(r"[a-z][a-z0-9+.-]*://([a-z0-9._-]+|\[[0-9a-f:.]+\])(:\d{1,5})?")
_RATE_RE = re.compile(r"^\d+/(second|minute|hour|day)$")


def _zero_rate_message(info: ValidationInfo) -> str:
    return (
        f"{env_name(str(info.field_name))}: the count must be 1 or more (0 would refuse everything)"
    )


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


_running: Settings | None = None


def mark_running() -> None:
    """Remember the settings this process started with.

    A setting that applies at restart keeps its startup value until then; the
    console compares it with the configured one to report a pending restart.
    """
    global _running
    _running = get_settings()


def running_settings() -> Settings | None:
    """The settings this process started with (``None`` before the server starts)."""
    return _running


def _startup_settings() -> Settings:
    """The settings a ``restart`` accessor reads: the startup ones once the server runs.

    A console change to such a setting must wait for the restart as a whole.
    Read from the current settings, it would reach the code that asks on each
    request and not the middleware built at startup.
    """
    return _running or get_settings()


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


def export_options(options: dict[str, str | int | bool | None]) -> None:
    """Put the given options (by ``Settings`` field) into the environment.

    An option wins over the environment, so it becomes the environment's value:
    everything that reads the settings then sees what the process runs with
    (the console's TLS state and locked settings, the auto-reload child). An
    option that was not given (``None``, ``False``, empty) changes nothing.
    """
    given = {env_name(field): str(value) for field, value in options.items() if value}
    for key in [key for key in os.environ if key.upper() in given]:
        del os.environ[key]
    os.environ.update(given)
    get_settings.cache_clear()


def describe_settings_error(exc: BaseException) -> str | None:
    """Reasons *exc* gives for invalid ``HSYNC_*`` variables, ``None`` for other errors."""
    return _describe_settings_error(exc, Settings.__name__)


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
    return _startup_settings().log_level


def get_log_format() -> str:
    """Get log output format from environment (late binding)."""
    return _startup_settings().log_format


def get_tz() -> str:
    """Get the configured IANA timezone (late binding)."""
    return _startup_settings().tz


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
    return _startup_settings().rate_limit_default


def get_rate_limit_upload() -> str:
    """Get upload endpoint rate limit from environment (late binding)."""
    return _startup_settings().rate_limit_upload


def get_rate_limit_download() -> str:
    """Get download endpoint rate limit from environment (late binding)."""
    return _startup_settings().rate_limit_download


def get_rate_limit_ws_messages() -> str:
    """Get WebSocket message rate limit from environment (late binding)."""
    return _startup_settings().rate_limit_ws_messages


def get_rate_limit_admin() -> str:
    """Get admin endpoint rate limit from environment (late binding)."""
    return get_settings().rate_limit_admin


def get_trusted_proxies() -> frozenset[str]:
    """Get trusted reverse-proxy IPs from environment (late binding)."""
    return get_settings().trusted_proxies_set


def get_max_upload_size() -> int:
    """Get maximum upload size in bytes from environment (late binding)."""
    return _startup_settings().max_upload_size


def get_max_buckets_per_account() -> int:
    """Maximum buckets a single account may own (0 = unlimited; late binding)."""
    return get_settings().max_buckets_per_account


def get_max_storage_per_account() -> int:
    """Bytes an account's owned buckets may hold in total (0 = unlimited; late binding)."""
    return get_settings().max_storage_per_account


def get_rate_limit_auth() -> str:
    """Full token verifications allowed per client network (late binding)."""
    return get_settings().rate_limit_auth


def get_rate_limit_bucket_probe() -> str:
    """Refused bucket names allowed per account (late binding)."""
    return get_settings().rate_limit_bucket_probe


def get_admin_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Networks allowed to call the admin API; empty = unrestricted (late binding)."""
    return get_settings().admin_networks


def get_max_request_body_size() -> int:
    """Get the effective hard cap on HTTP request bodies in bytes (late binding).

    An explicit ``HSYNC_MAX_REQUEST_BODY_SIZE`` always wins; otherwise the cap
    is ``max_upload_size`` plus multipart headroom, so a legal upload at the
    size limit still fits. ``0`` disables the cap (both settings unlimited).
    """
    settings = _startup_settings()
    if settings.max_request_body_size > 0:
        return settings.max_request_body_size
    if settings.max_upload_size > 0:
        return settings.max_upload_size + MAX_REQUEST_BODY_OVERHEAD
    return 0


def get_max_metadata_request_body_size() -> int:
    """Cap on a non-multipart request body in bytes (late binding).

    ``0`` means "no separate cap": the multipart cap applies to every body.
    """
    return _startup_settings().max_metadata_request_body_size


def get_max_in_flight_bodies() -> int:
    """Concurrent multipart transfer bodies allowed process-wide (0 = unlimited)."""
    return _startup_settings().max_in_flight_bodies


def get_max_in_flight_bodies_per_ip() -> int:
    """Per-client-IP share of the in-flight transfer budget (0 = unlimited)."""
    return _startup_settings().max_in_flight_bodies_per_ip


def get_max_concurrent_downloads() -> int:
    """Concurrent download streams allowed process-wide (0 = unlimited)."""
    return get_settings().max_concurrent_downloads


def get_body_stall_timeout_seconds() -> float:
    """Seconds without progress before a body receive is abandoned (0 = off)."""
    return _startup_settings().body_stall_timeout_seconds


def get_cors_enabled() -> bool:
    """Get CORS enabled flag from environment (late binding)."""
    return _startup_settings().cors_enabled


def get_cors_origins() -> list[str]:
    """Get parsed CORS origins list from environment (late binding)."""
    return _startup_settings().cors_origins_list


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
    return _startup_settings().rate_limit_delta


def get_rate_limit_stream() -> str:
    """Get the early-transfer session rate limit from environment (late binding)."""
    return _startup_settings().rate_limit_stream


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


def get_webui_enabled() -> bool:
    """Get the web admin console flag (late binding)."""
    return get_settings().webui_enabled


def get_expose_version_headers() -> bool:
    """Get the response version-header disclosure flag (late binding)."""
    return get_settings().expose_version_headers


def get_update_check() -> bool:
    """Get the automatic release-check flag (late binding)."""
    return get_settings().update_check


def get_tombstone_ttl_days() -> int:
    """Get tombstone retention window in days from environment (late binding)."""
    return _startup_settings().tombstone_ttl_days


def get_history_retention_days() -> int:
    """Get the preserved-versions window in days; ``0`` disables the store (late binding)."""
    return get_settings().history_retention_days

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Settings changed from the web console, and the catalogue that says which ones.

The console writes its changes to ``<state_dir>/settings.json``, a JSON object
keyed by environment variable (``{"HSYNC_MAX_UPLOAD_SIZE": 21474836480}``). The
file sits below the environment: a variable set in the environment or the
env-file always wins, and the console shows that setting as locked. Only the
settings :data:`CATALOGUE` marks editable are read from the file; the critical
ones (credentials, networks the admin API trusts, the admin and sign-in rate
limits, bind address, paths, TLS) change only in the environment, so a console
session can never lock the operator out or move the data.

Each setting also says when a change takes effect: ``live`` settings are read
on every use, ``restart`` settings are read once at startup.

Consumers: ``hsync_server.config`` (the settings source),
``hsync_server.api.admin_server`` (the console's configuration endpoints).
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from loguru import logger as log

__all__ = [
    "BYTE_SIZES",
    "CATALOGUE",
    "GROUPS",
    "SETTINGS_FILE_NAME",
    "Apply",
    "Group",
    "SettingSpec",
    "read_overrides",
    "write_overrides",
]

SETTINGS_FILE_NAME: Final[str] = "settings.json"

Group = Literal[
    "network",
    "security",
    "tls",
    "storage",
    "transfers",
    "rate_limits",
    "websocket",
    "logging",
    "development",
]
Apply = Literal["live", "restart"]

#: Display order of the groups.
GROUPS: Final[tuple[Group, ...]] = (
    "network",
    "security",
    "tls",
    "storage",
    "transfers",
    "rate_limits",
    "websocket",
    "logging",
    "development",
)


@dataclass(frozen=True)
class SettingSpec:
    """Where a setting is shown, whether the console may change it, and when it applies."""

    group: Group
    apply: Apply
    editable: bool = True


def _fixed(group: Group) -> SettingSpec:
    """A critical setting: changed only in the environment, read at startup."""
    return SettingSpec(group, "restart", editable=False)


#: Every field of ``hsync_server.config.Settings``, in display order within its group.
CATALOGUE: Final[dict[str, SettingSpec]] = {
    # Network
    "host": _fixed("network"),
    "port": _fixed("network"),
    "allow_plaintext": _fixed("network"),
    "trusted_proxies": _fixed("network"),
    "cors_enabled": SettingSpec("network", "restart"),
    "cors_origins": SettingSpec("network", "restart"),
    "expose_version_headers": SettingSpec("network", "live"),
    "update_check": SettingSpec("network", "live"),
    # Security
    "admin_key": _fixed("security"),
    "admin_allowed_networks": _fixed("security"),
    "webui_enabled": _fixed("security"),
    "rate_limit_auth": _fixed("security"),
    "rate_limit_bucket_probe": _fixed("security"),
    # TLS
    "ssl_enabled": _fixed("tls"),
    "ssl_certfile": _fixed("tls"),
    "ssl_keyfile": _fixed("tls"),
    "ssl_cert_dir": _fixed("tls"),
    # Storage
    "buckets": _fixed("storage"),
    "state_dir": _fixed("storage"),
    "min_free_disk_space": SettingSpec("storage", "live"),
    "max_buckets_per_account": SettingSpec("storage", "live"),
    "max_storage_per_account": SettingSpec("storage", "live"),
    "tombstone_ttl_days": SettingSpec("storage", "restart"),
    "history_retention_days": SettingSpec("storage", "live"),
    # Transfers
    "max_upload_size": SettingSpec("transfers", "restart"),
    "max_request_body_size": SettingSpec("transfers", "restart"),
    "max_metadata_request_body_size": SettingSpec("transfers", "restart"),
    "max_in_flight_bodies": SettingSpec("transfers", "restart"),
    "max_in_flight_bodies_per_ip": SettingSpec("transfers", "restart"),
    "max_concurrent_downloads": SettingSpec("transfers", "live"),
    "body_stall_timeout_seconds": SettingSpec("transfers", "restart"),
    "compression_enabled": SettingSpec("transfers", "live"),
    "delta_enabled": SettingSpec("transfers", "live"),
    "delta_token_ttl": SettingSpec("transfers", "live"),
    # Rate limits
    "rate_limit_default": SettingSpec("rate_limits", "restart"),
    "rate_limit_upload": SettingSpec("rate_limits", "restart"),
    "rate_limit_download": SettingSpec("rate_limits", "restart"),
    "rate_limit_delta": SettingSpec("rate_limits", "restart"),
    "rate_limit_admin": _fixed("rate_limits"),
    "rate_limit_ws_messages": SettingSpec("rate_limits", "restart"),
    # WebSocket
    "ws_heartbeat_interval": SettingSpec("websocket", "live"),
    "ws_heartbeat_timeout": SettingSpec("websocket", "live"),
    "ws_auth_timeout": SettingSpec("websocket", "live"),
    "ws_max_connections": SettingSpec("websocket", "live"),
    "ws_max_connections_per_ip": SettingSpec("websocket", "live"),
    # Logging
    "log_level": SettingSpec("logging", "restart"),
    "log_format": SettingSpec("logging", "restart"),
    "log_file": _fixed("logging"),
    "tz": SettingSpec("logging", "restart"),
    # Development
    "enable_docs": SettingSpec("development", "restart"),
    "reload": _fixed("development"),
}

#: Integer settings measured in bytes (the console edits them with a unit).
BYTE_SIZES: Final[frozenset[str]] = frozenset(
    {
        "min_free_disk_space",
        "max_storage_per_account",
        "max_upload_size",
        "max_request_body_size",
        "max_metadata_request_body_size",
    }
)

_write_lock = threading.Lock()


def _fsync_directory(directory: Path) -> None:
    """Make the rename durable: a crash right after it must not undo the save."""
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_overrides(path: Path) -> dict[str, Any]:
    """The stored changes, keyed by environment variable; ``{}`` if none can be read.

    A missing file is the normal case. An unreadable or malformed one is logged
    and ignored, so a hand-edited file never keeps the server from starting.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        log.warning(f"Ignoring the console settings in {path}: {exc}")
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        log.warning(f"Ignoring the console settings in {path}: not valid JSON ({exc})")
        return {}
    if not isinstance(data, dict):
        log.warning(f"Ignoring the console settings in {path}: not a JSON object")
        return {}
    return {str(key): value for key, value in data.items()}


def write_overrides(path: Path, values: dict[str, Any]) -> None:
    """Replace the stored changes atomically; the file is readable by its owner only.

    An empty mapping removes the file.
    """
    with _write_lock:
        if not values:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                json.dump(dict(sorted(values.items())), handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            _fsync_directory(path.parent)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

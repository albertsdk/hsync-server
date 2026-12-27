"""
Entry point for running hsync_server as a module.

Usage:
    python -m hsync_server [options]

This module allows the package to be run directly using Python's -m flag.
"""

from __future__ import annotations

import atexit
import os
import sys
import time
from pathlib import Path
from typing import Annotated

import typer
import uvicorn
from hsync_common.constants import WS_MAX_MESSAGE_BYTES
from hsync_common.endpoint import parse_host_port
from hsync_common.net import is_loopback_host
from hsync_common.runtime import ColorMode, runtime_summary
from hsync_common.time_utils import SECONDS_PER_DAY
from pydantic import ValidationError

from hsync_server.cli.common import _fail
from hsync_server.cli.registry import app
from hsync_server.config import (
    describe_settings_error,
    export_options,
    get_allow_plaintext,
    get_host,
    get_log_level,
    get_port,
    get_reload,
    get_settings,
    get_ssl_cert_dir,
    get_ssl_certfile,
    get_ssl_enabled,
    get_ssl_keyfile,
    load_env_file,
)
from hsync_server.constants import HSYNC_VERSION, SYSTEM_CONFIG_FILE
from hsync_server.http_protocol import HeaderDeadlineH11Protocol
from hsync_server.logger import VALID_LOG_LEVELS, setup_logging
from hsync_server.server_info import read_certificate_summary, set_served_certificate
from hsync_server.ssl_utils import get_ssl_config
from hsync_server.state_maintenance import close_shared_state

# Warn when the served TLS certificate is within this many days of expiry.
_CERT_EXPIRY_WARN_DAYS = 30


def _version_callback(value: bool) -> None:
    """Show version and exit."""
    if value:
        print(f"hsync-server {HSYNC_VERSION}")
        raise typer.Exit


def _validate_log_level(value: str | None) -> str | None:
    """Validate log level against valid options."""
    if value is not None and value not in VALID_LOG_LEVELS:
        raise typer.BadParameter(
            f"Invalid log level '{value}'. Must be one of: {', '.join(VALID_LOG_LEVELS)}"
        )
    return value


def _load_system_env_file() -> Path | None:
    """Load the conffile shipped by the .deb/.rpm, if this is a frozen build.

    systemd injects the same file as ``EnvironmentFile`` for the service; loading
    it here too makes ``hsync-server`` and ``hsync-server admin …`` resolve the
    packaged data paths identically. A source checkout never reads it, so a
    developer machine that also has the package installed keeps its own
    ``HSYNC_*`` values. Variables already in the environment win (dotenv does not
    override them), so an exported value or CLI flag still takes precedence.

    Returns:
        The loaded path, or ``None`` when no conffile was applied.

    Raises:
        PermissionError: The conffile exists but the caller cannot read it (it
            is root-only). Falling back to the built-in defaults would act on a
            different, usually empty, data tree.
    """
    if not getattr(sys, "frozen", False):
        return None
    path = Path(SYSTEM_CONFIG_FILE)
    try:
        path.stat()
    except FileNotFoundError:
        return None
    load_env_file(str(path))
    return path


_PACKAGED_CONFIG_ENV_KEYS = ("HSYNC_BUCKETS", "HSYNC_STATE_DIR")


def _config_injected_by_systemd() -> bool:
    """True when the conffile's settings are already present in the environment."""
    return any(key in os.environ for key in _PACKAGED_CONFIG_ENV_KEYS)


def _resolve_bind_host_port(host: str | None, port: int | None) -> tuple[str, int | None]:
    """Resolve the bind address/port from ``--host``/``--port``.

    ``--host`` may carry a port (``HOST[:PORT]``); that port and ``--port`` are
    mutually exclusive. Without ``--host`` the configured ``HSYNC_HOST`` wins
    (loopback by default, so nothing is reachable from the network unless the
    operator says so). ``port`` may be ``None`` so the env/default fallback is
    applied later by the caller.
    """
    bind_host = get_host()
    bind_port = port
    if host is not None:
        try:
            hp = parse_host_port(host)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
        bind_host = hp.host
        if hp.port is not None:
            if port is not None:
                raise typer.BadParameter(
                    "specify the port either in --host HOST:PORT or with --port, not both"
                )
            bind_port = hp.port
    return bind_host, bind_port


def _record_served_certificate(cert_path: str | None, log) -> None:
    """Record the served TLS certificate and warn when it is near or past expiry.

    A pinned service identity lives for 20 years (ADR-0037), so an expiring
    certificate means the deployment is old and should be rotated with
    ``admin tls rotate``. The record feeds the admin overview.
    """
    summary = read_certificate_summary(cert_path) if cert_path else None
    set_served_certificate(summary)
    if summary is None:
        return
    days_left = int((summary.not_valid_after - time.time()) // SECONDS_PER_DAY)
    if days_left <= _CERT_EXPIRY_WARN_DAYS:
        log.warning(
            f"TLS certificate {cert_path} expires in {days_left} day(s); rotate it with "
            "'hsync-server admin tls rotate'."
        )


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    # -------------------------------------------------------------------------
    # Server options
    # -------------------------------------------------------------------------
    host: Annotated[
        str | None,
        typer.Option(
            "--host",
            help=(
                "Bind address, optionally with a port (HOST[:PORT], e.g. "
                "0.0.0.0:9753 or [::1]:9753). Default: 127.0.0.1 (loopback)."
            ),
            metavar="HOST[:PORT]",
            rich_help_panel="Server",
        ),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option(
            "-p",
            "--port",
            help=(
                "Server port (default: 9753). Mutually exclusive with a port in --host HOST:PORT."
            ),
            metavar="PORT",
            rich_help_panel="Server",
        ),
    ] = None,
    log_level: Annotated[
        str | None,
        typer.Option(
            "--log-level",
            help=f"Log level: {', '.join(VALID_LOG_LEVELS)} (default: info).",
            metavar="LEVEL",
            callback=_validate_log_level,
            rich_help_panel="Server",
        ),
    ] = None,
    color: Annotated[
        ColorMode,
        typer.Option(
            "--color",
            help="Colorize log output: auto (only on a terminal), always, never.",
            rich_help_panel="Server",
        ),
    ] = ColorMode.AUTO,
    # -------------------------------------------------------------------------
    # SSL/TLS options
    # -------------------------------------------------------------------------
    ssl_enabled: Annotated[
        bool,
        typer.Option(
            "--ssl",
            help="Enable HTTPS/WSS. Auto-generates certificates if not provided.",
            rich_help_panel="SSL/TLS",
        ),
    ] = False,
    ssl_certfile: Annotated[
        str | None,
        typer.Option(
            "--ssl-cert",
            help="Path to SSL certificate file (PEM format).",
            metavar="FILE",
            rich_help_panel="SSL/TLS",
        ),
    ] = None,
    ssl_keyfile: Annotated[
        str | None,
        typer.Option(
            "--ssl-key",
            help="Path to SSL private key file (PEM format).",
            metavar="FILE",
            rich_help_panel="SSL/TLS",
        ),
    ] = None,
    ssl_cert_dir: Annotated[
        str | None,
        typer.Option(
            "--ssl-cert-dir",
            help="Directory for auto-generated certificates (default: ./certs).",
            metavar="DIR",
            rich_help_panel="SSL/TLS",
        ),
    ] = None,
    # -------------------------------------------------------------------------
    # General options
    # -------------------------------------------------------------------------
    env_file: Annotated[
        str | None,
        typer.Option(
            "--env-file",
            help="Load environment variables from file (replaces the packaged conffile).",
            metavar="PATH",
        ),
    ] = None,
    version: Annotated[
        bool | None,
        typer.Option(
            "-V",
            "--version",
            help="Show version and exit.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = None,
) -> None:
    """
    HSYNC Server - HTTP-based file synchronization server.

    Central server for HSYNC clients. Manages buckets (shared directories),
    handles file uploads/downloads via REST API, and broadcasts real-time
    events to connected clients via WebSocket.

    [bold]Option Groups:[/bold]

        [cyan]Server[/cyan]      Network port and logging configuration
        [cyan]SSL/TLS[/cyan]     HTTPS/WSS encryption settings

    [bold]Examples:[/bold]

        [dim]# Start server on default port (9753)[/dim]
        $ hsync-server

        [dim]# Start server on custom port[/dim]
        $ hsync-server --port 9000

        [dim]# Start with HTTPS enabled (auto-generates certificates)[/dim]
        $ hsync-server --ssl

        [dim]# Start with custom SSL certificates[/dim]
        $ hsync-server --ssl --ssl-cert /path/to/cert.pem --ssl-key /path/to/key.pem

        [dim]# Start with debug logging[/dim]
        $ hsync-server --log-level debug

        [dim]# Load configuration from environment file[/dim]
        $ hsync-server --env-file /path/to/prod.env

    [bold]Environment Variables:[/bold]

        HSYNC_ADMIN_KEY         Built-in admin secret (64 hex, optional)
        HSYNC_BUCKETS           Path to buckets directory
        HSYNC_STATE_DIR         Path to state DB directory
        HSYNC_CORS_ENABLED      Enable CORS (true/false)
        HSYNC_CORS_ORIGINS      Allowed CORS origins (comma-separated)
        HSYNC_MAX_UPLOAD_SIZE   Maximum upload size in bytes
        HSYNC_RATE_LIMIT_*      Rate limit settings
        HSYNC_TRUSTED_PROXIES   Trusted reverse proxies for X-Forwarded-For

    [bold]Project:[/bold]

        https://github.com/albertsdk/hsync-server

    [bold]Authors:[/bold]

        Alberto Basso
    """
    # Resolve the configuration source before any setting is read: an explicit
    # --env-file replaces the packaged conffile, which a frozen build reads by
    # itself so a manual start and the admin CLI see the packaged paths.
    configured_from: Path | None = None
    if env_file:
        try:
            load_env_file(env_file)
        except FileNotFoundError as e:
            _fail(str(e))
        configured_from = Path(env_file)
    else:
        try:
            configured_from = _load_system_env_file()
        except PermissionError:
            if _config_injected_by_systemd():
                # The packaged unit runs the daemon as `_hsync-server`; systemd
                # read the root-only conffile as root and injected its HSYNC_*
                # values via EnvironmentFile=. Re-reading it here cannot succeed
                # and is unnecessary, so keep the injected configuration. Only a
                # non-root run with no injected config is a hard error (the CLI
                # case), which is what keeps `admin ...` from acting on defaults.
                configured_from = None
            else:
                _fail(
                    f"cannot read {SYSTEM_CONFIG_FILE}: permission denied. Run the "
                    "command as root (the conffile is root-only) or pass --env-file."
                )

    # If a subcommand was invoked (e.g. "admin"), let it handle the call.
    if ctx.invoked_subcommand is not None:
        return

    # Get configuration values (CLI args take precedence over env vars).
    bind_host, bind_port = _resolve_bind_host_port(host, port)
    export_options(
        {
            "host": bind_host if host is not None else None,
            "port": bind_port,
            "log_level": log_level,
            "ssl_enabled": ssl_enabled,
            "ssl_certfile": ssl_certfile,
            "ssl_keyfile": ssl_keyfile,
            "ssl_cert_dir": ssl_cert_dir,
        }
    )
    effective_log_level = get_log_level()
    effective_host = get_host()
    effective_port = get_port()
    effective_ssl_enabled = get_ssl_enabled()
    effective_ssl_certfile = get_ssl_certfile()
    effective_ssl_keyfile = get_ssl_keyfile()
    effective_ssl_cert_dir = get_ssl_cert_dir()

    # Reject an unusable storage root here, with one actionable line: the
    # lifespan hash preload would otherwise abort startup with a traceback.
    from hsync_server import config as server_config

    buckets_path = server_config.get_buckets_path()
    if not Path(buckets_path).is_dir():
        _fail(
            f"buckets directory not found: {buckets_path}. Set HSYNC_BUCKETS to the "
            f"directory holding the buckets (packaged installs read it from {SYSTEM_CONFIG_FILE})."
        )

    # Configure logging before starting the server. An unwritable log file (a
    # root-owned leftover from a manual run, a read-only mount) is a
    # configuration error: report it as one line instead of a loguru traceback.
    try:
        log = setup_logging(level=effective_log_level, color=color)
    except OSError as exc:
        _fail(
            f"cannot open the log file {server_config.get_log_file()}: {exc}. "
            "It must be writable by the user running the server (a file created "
            "by a previous root run keeps root ownership)."
        )

    log.info(f"HSYNC Server v{HSYNC_VERSION}")
    if configured_from is not None:
        log.info(f"Loaded configuration from {configured_from}")
    log.info(runtime_summary())

    # Get SSL configuration (empty dict if SSL disabled)
    ssl_config = get_ssl_config(
        ssl_enabled=effective_ssl_enabled,
        ssl_certfile=effective_ssl_certfile or None,
        ssl_keyfile=effective_ssl_keyfile or None,
        ssl_cert_dir=effective_ssl_cert_dir,
    )

    # Record the certificate this process serves (the admin overview reports it)
    # and warn when it is near or past expiry: a pinned identity lives 20
    # years, so an expiring one means the operator must `admin tls rotate`.
    _record_served_certificate(ssl_config.get("ssl_certfile") if ssl_config else None, log)

    # Fail closed: a cleartext API on a routable interface puts the bearer token
    # and the payload on the network. The three sanctioned setups are loopback,
    # built-in TLS, or an explicit opt-in for a backend only a TLS terminator
    # can reach.
    if (
        not effective_ssl_enabled
        and not is_loopback_host(effective_host)
        and not get_allow_plaintext()
    ):
        log.error(
            f"Refusing to serve plaintext HTTP/WS on {effective_host}: the API "
            "key and file contents would travel unencrypted."
        )
        _fail(
            f"refusing to serve plaintext on {effective_host}. Bind loopback "
            "(HSYNC_HOST=127.0.0.1 or --host 127.0.0.1), enable TLS (--ssl or "
            "HSYNC_SSL_ENABLED=true), or set HSYNC_ALLOW_PLAINTEXT=true when a "
            "TLS-terminating proxy is the only reachable path."
        )

    if effective_ssl_enabled:
        log.info(f"Starting HSYNC server with HTTPS/WSS on port {effective_port}")
        log.info(f"Certificate: {ssl_config.get('ssl_certfile', 'N/A')}")
    else:
        log.info(f"Starting HSYNC server with HTTP/WS on port {effective_port}")
        log.warning(
            "SSL is disabled: HSYNC clients only speak https://, so they can reach "
            "this server only through a TLS-terminating proxy. Communication is NOT "
            "encrypted!"
        )

    # Canonical "serving" line: operators can find the exact URL (and whether
    # the API docs are exposed) without deriving SSL settings by themselves.
    scheme = "https" if effective_ssl_enabled else "http"
    log.info(f"Serving at {scheme}://localhost:{effective_port}")
    if get_settings().enable_docs:
        log.info(f"API documentation: {scheme}://localhost:{effective_port}/docs")
        if not is_loopback_host(effective_host):
            log.warning(
                f"API documentation is reachable on every interface ({effective_host}). "
                "Swagger UI and the OpenAPI schema map the whole API for "
                "unauthenticated callers: set HSYNC_ENABLE_DOCS=false in production."
            )

    # One serving process (see ``instance_lock``): no ``workers`` argument.
    reload_enabled = get_reload()

    uvicorn.run(
        "hsync_server.main:app",
        host=effective_host,
        port=effective_port,
        log_level=effective_log_level,
        reload=reload_enabled,
        # No ``Server: uvicorn``: the header identifies the stack to every probe
        # and is consumed by no client.
        server_header=False,
        # The client address is resolved by the app alone, from HSYNC_TRUSTED_PROXIES
        # (``rate_limiter.resolve_client_address``). uvicorn's own default would
        # rewrite it from X-Forwarded-For for every loopback peer, so a same-host
        # proxy that forwards a client-supplied header would let it spoof the
        # address the admin networks, the console and the rate limits check.
        proxy_headers=False,
        # Keep the loggers setup_logging routed to loguru: uvicorn's own config
        # would give its startup and access lines a format of their own.
        log_config=None,
        # The shared frame ceiling (the clients enforce the same one): uvicorn's
        # 16 MiB default would let an unauthenticated socket make the server
        # buffer and parse a giant auth frame.
        ws_max_size=WS_MAX_MESSAGE_BYTES,
        # uvicorn's h11 protocol with an absolute deadline on each request head:
        # its own keep-alive timer restarts on every byte, so a trickling client
        # could hold a socket forever (see ``hsync_server.http_protocol``).
        http=HeaderDeadlineH11Protocol,
        **ssl_config,
    )


def run() -> None:
    """Entry point for the CLI application."""
    # The lifespan covers a served process; the admin subcommands never enter
    # it, so their state DB would otherwise be left to the garbage collector.
    # The close is idempotent, so a served process closes twice by design.
    atexit.register(close_shared_state)
    try:
        app()
    except ValidationError as exc:
        # The settings are validated on first use, which differs per command.
        reason = describe_settings_error(exc)
        if reason is None:
            raise
        typer.echo(f"Error: invalid configuration: {reason}", err=True)
        sys.exit(1)


if __name__ == "__main__":
    run()

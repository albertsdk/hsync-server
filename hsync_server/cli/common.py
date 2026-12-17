# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Helpers shared by the ``hsync-server admin`` command modules."""

from __future__ import annotations

from pathlib import Path
from typing import NoReturn

import typer

# Appended to the instance-lock refusal of the commands that drop bucket state.
SERVER_RUNNING_HINT = (
    "Run it through the REST API while the server is serving, or stop the server first."
)


def _fail(message: str) -> NoReturn:
    """Print an ``Error: <message>`` line to stderr and exit with status 1.

    Single CLI error path: every command reports failures with the same prefix
    and exit code instead of repeating the echo+Exit pair.
    """
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(1) from None


def _exit_account_not_found() -> NoReturn:
    """Emit the canonical "account not found" CLI error and exit with code 1."""
    _fail("account not found")


def _require_valid_bucket(bucket: str) -> None:
    """Reject a malformed bucket name before any path or DB use.

    ``bucket_create``/``bucket_delete`` validate through the provisioning
    layer; the membership commands operate directly on the store and the
    filesystem, so they validate here too.
    """
    from hsync_common.path_validation import is_valid_bucket_name

    if not is_valid_bucket_name(bucket):
        _fail(f"invalid bucket name: {bucket!r}")


def _resolve_bucket_root(bucket: str | None) -> Path:
    """Validate the optional *bucket* and return the existing buckets root.

    Shared by the maintenance commands, which all checked the root (and the
    per-bucket subdirectory when one is named) before touching the store.
    """
    from hsync_server.config import get_buckets_path

    if bucket is not None:
        _require_valid_bucket(bucket)
    root = Path(get_buckets_path())
    if not root.is_dir():
        _fail(f"buckets root does not exist: {root}")
    if bucket is not None and not (root / bucket).is_dir():
        _fail(f"bucket does not exist: {bucket}")
    return root

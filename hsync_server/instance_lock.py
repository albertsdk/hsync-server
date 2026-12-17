# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Single-process guard for the serving process.

The server keeps per-bucket state in process memory: the version and tombstone
store mirrors, the per-bucket locks, the rename-journal retry set, the SHA-256
cache, the WebSocket registry and the rate-limit counters. A second serving
process on the same state directory would act on stale copies of that state, so
the lifespan holds an exclusive ``flock`` on ``<state_dir>/server/.server.lock``
for the whole time it serves. Whatever starts the second process (two
``hsync-server`` instances, ``uvicorn --workers N``, two containers sharing a
volume), it fails at startup instead of serving.

Most admin CLI commands run alongside the server: they only touch rows that
the server re-reads, and SQLite serializes the writes. The commands that drop a
bucket's sync state (bucket deletion, cascading account deletion) take the lock
through :func:`exclusive_state_access` instead, because the serving process
caches that state and holds its DB open; they refuse while the server runs.
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from hsync_common.constants import SERVER_STATE_SUBDIR

from hsync_server.config import get_state_dir

__all__ = [
    "INSTANCE_LOCK_FILENAME",
    "ServerAlreadyRunningError",
    "acquire_instance_lock",
    "exclusive_state_access",
    "instance_lock_path",
    "release_instance_lock",
]

INSTANCE_LOCK_FILENAME = ".server.lock"


class ServerAlreadyRunningError(RuntimeError):
    """Another serving process already holds the state directory."""


def instance_lock_path() -> Path:
    """Return the lock file guarding the state directory."""
    return Path(get_state_dir()) / SERVER_STATE_SUBDIR / INSTANCE_LOCK_FILENAME


def acquire_instance_lock() -> int:
    """Take the exclusive instance lock; return its descriptor.

    Raises:
        ServerAlreadyRunningError: another process holds the lock.
        OSError: the lock file could not be created or opened.
    """
    path = instance_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # flock needs no write access: a read-only, world-readable file stays usable
    # by the service account when a root admin CLI created it first.
    fd = os.open(path, os.O_CREAT | os.O_RDONLY, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise ServerAlreadyRunningError(
            f"Another HSYNC server process is already serving the state directory "
            f"{path.parent.parent} (lock: {path})."
        ) from None
    except BaseException:
        os.close(fd)
        raise
    return fd


def release_instance_lock(fd: int) -> None:
    """Release and close a descriptor returned by :func:`acquire_instance_lock`."""
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


@contextmanager
def exclusive_state_access() -> Iterator[None]:
    """Hold the instance lock around an admin CLI command (no server running).

    Raises:
        ServerAlreadyRunningError: a server is serving the state directory.
    """
    fd = acquire_instance_lock()
    try:
        yield
    finally:
        release_instance_lock(fd)

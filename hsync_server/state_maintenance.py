# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
State-DB maintenance for HSYNC Server (ADR-0025).

The server prunes version/tombstone rows on every mutation, but without
auto-vacuum the freed pages would linger in the per-bucket DBs forever. This
module runs a lightweight ``incremental_vacuum`` on a fixed cadence while the
server is serving (offloaded to a worker thread so the event loop never blocks)
and a full ``VACUUM`` at the startup/shutdown process boundaries where no
request is in flight. Only the DBs this server owns are touched — every
``<state_dir>/server/*.db`` (one per bucket, plus the global ``_auth.db``) — never
a shared client file.

The startup VACUUM only runs when a DB's freelist holds at least
``_STARTUP_VACUUM_MIN_FREELIST_PAGES`` free pages, so a clean restart never
pays a redundant full-file rewrite.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from hsync_common.constants import SERVER_STATE_SUBDIR
from hsync_common.models.sqlstore import (
    INCREMENTAL_VACUUM_INTERVAL_S,
    reset_state_db_cache,
    state_db_freelist_count,
)
from hsync_common.models.state_maintenance import (
    incremental_vacuum_state_dbs,
    vacuum_state_dbs,
)
from loguru import logger as log

from hsync_server.config import get_state_dir

__all__ = [
    "close_shared_state",
    "run_periodic_incremental_vacuum",
    "vacuum_on_shutdown",
    "vacuum_on_startup",
]

# A startup VACUUM below this many free pages is not worth a full rebuild
# (4 KiB pages, so 1000 pages ≈ 4 MiB). Only crash recovery is expected to
# exceed it; clean shutdowns reclaim to zero on the way out.
_STARTUP_VACUUM_MIN_FREELIST_PAGES = 1000


def _server_state_db_files() -> list[Path]:
    """Return the server's state DB files (per-bucket + auth), if any."""
    directory = Path(get_state_dir()) / SERVER_STATE_SUBDIR
    if not directory.is_dir():
        return []
    try:
        return sorted(p for p in directory.glob("*.db") if p.is_file())
    except OSError:  # pragma: no cover - defensive
        return []


def vacuum_on_startup() -> None:
    """Reclaim free space left by a previous (possibly crashed) session.

    Skipped per DB when the freelist is already small (clean restart) so startup
    is never delayed by a redundant full rebuild.
    """
    due: list[Path] = []
    for db in _server_state_db_files():
        try:
            freelist = state_db_freelist_count(db)
        except Exception as exc:  # pragma: no cover - defensive
            log.debug(f"State DB freelist probe skipped: {exc}")
            continue
        if freelist < _STARTUP_VACUUM_MIN_FREELIST_PAGES:
            log.debug(f"State DB VACUUM (startup) skipped: freelist={freelist} below threshold")
            continue
        due.append(db)
    vacuum_state_dbs(due, when="startup")


def vacuum_on_shutdown() -> None:
    """Reclaim free space accumulated during this session, at graceful shutdown."""
    vacuum_state_dbs(_server_state_db_files(), when="shutdown")


def close_shared_state() -> None:
    """Release the process-wide SQLite handles this process opened.

    Called at graceful shutdown and, through ``atexit``, on the exit paths that
    never enter the lifespan (the admin subcommands). The caches are process-wide
    singletons, so the order matters: drop the wrappers that hold a reference to
    a connection first, then close and drop the connections themselves. Every
    step is idempotent, so a second call — or one after a failed startup — is
    harmless, and the next use re-opens the DB instead of failing.
    """
    # Local imports: the vacuum paths do not need them, and ``main`` imports this
    # module early — the auth store and the version/tombstone registries are
    # pulled in only when a process is actually shutting down.
    from hsync_server import tombstones, versions
    from hsync_server.auth_store import reset_auth_cache

    reset_auth_cache()
    versions.reset_cache()
    tombstones.reset_cache()
    reset_state_db_cache()
    log.debug("State DB handles released")


def _incremental_vacuum_once() -> None:
    """Reclaim one bounded batch of free pages per DB, best-effort."""
    incremental_vacuum_state_dbs(_server_state_db_files())


async def run_periodic_incremental_vacuum(stop: asyncio.Event) -> None:
    """Loop that reclaims free pages every ``INCREMENTAL_VACUUM_INTERVAL_S``.

    Waits on *stop* so the lifespan can cancel it on shutdown; the SQLite call
    runs in a worker thread so the event loop is never blocked.
    """
    while True:
        try:
            await asyncio.wait_for(stop.wait(), timeout=INCREMENTAL_VACUUM_INTERVAL_S)
            return
        except TimeoutError:
            pass
        await asyncio.to_thread(_incremental_vacuum_once)

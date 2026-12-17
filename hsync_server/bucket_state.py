# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Per-bucket sync state teardown (bucket deletion).

A bucket's versions, tombstones and rename journal live in its own state DB
(``<state_dir>/server/<bucket>.db``, ADR-0025), not in the auth DB that holds
its membership. Deleting a bucket must drop that state too: a bucket later
re-created under the same name would otherwise inherit the deleted one's
history (stale merge bases and deletion markers).
"""

from __future__ import annotations

import sqlite3

from hsync_common.models.folder import state_db_override
from hsync_common.models.sqlstore import get_state_db, remove_state_db

from hsync_server import tombstones, versions
from hsync_server.config import get_state_db_path
from hsync_server.rename_state import forget_pending_rename

__all__ = ["purge_bucket_state"]


def purge_bucket_state(bucket: str) -> None:
    """Forget *bucket*'s persisted and cached sync state.

    Runs under the bucket's tombstone and version locks (the order the rename
    settle path takes them), so no store mutation of this bucket interleaves.
    The per-bucket DB file is removed; with a shared ``HSYNC_STATE_DB`` only
    this bucket's rows are dropped.

    Raises:
        OSError: the per-bucket DB file could not be removed, or the shared
            DB could not be updated.
    """
    db_path = get_state_db_path(bucket)
    with tombstones.tombstone_lock(bucket), versions.version_lock(bucket):
        tombstones.evict_store(bucket)
        versions.evict_store(bucket)
        if state_db_override() is None:
            forget_pending_rename(bucket, None)
            remove_state_db(db_path)
            return
        db = get_state_db(db_path)
        try:
            with db.transaction():
                forget_pending_rename(bucket, db)
                db.forget_bucket(bucket)
        except sqlite3.Error as exc:
            raise OSError(f"Could not drop the sync state of bucket {bucket!r}: {exc}") from exc

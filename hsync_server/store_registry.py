# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Per-bucket state-DB identity resolution.

``versions.py`` (causal version store) and ``tombstones.py`` (deletion
markers) are per-bucket wrappers around the shared state DB. The fork- and
thread-safe registry they use lives in common
(:class:`hsync_common.models.store_registry.PerKeyStores`); this module only
resolves the server-specific ``(db_path, folder_id)`` pair for a bucket.
"""

from __future__ import annotations

from hsync_common.models.sqlstore import get_state_db

from hsync_server.config import get_state_db_path


def bucket_state_identity(bucket: str) -> tuple[str, str]:
    """Return ``(db_path, folder_id)`` for *bucket*'s shared state DB.

    Resolves the per-bucket DB path and ensures its folder UUID exists (minting
    it on first use). :mod:`versions` and :mod:`tombstones` both rendezvous their
    stores from this pair, so the identity resolution lives in one place.
    """
    db_path = get_state_db_path(bucket)
    folder_id = get_state_db(db_path).ensure_bucket_id(bucket)
    return db_path, folder_id

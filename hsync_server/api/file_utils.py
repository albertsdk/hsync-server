# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
File utility functions for HSYNC Server.

This module provides utility functions for file operations:
- Path safety validation (prevent traversal attacks)
- Timestamp updates
"""

from os import utime
from pathlib import Path

from hsync_common.clock import clamp_incoming_raw_mtime
from hsync_common.constants import HSYNCKEEP_FILENAME
from hsync_common.models.sentinel import (
    ensure_sentinel,
    is_sentinel_file,  # noqa: F401  (re-exported for server call sites)
    remove_empty_dir,
)
from hsync_common.time_utils import to_epoch
from loguru import logger as log


def ensure_sentinel_in_dir(dir_path: str) -> None:
    """Create a .hsynckeep sentinel if *dir_path* has no syncable entry.

    After a file is deleted the parent directory may become empty; the marker
    preserves the directory structure during sync. The rule itself is shared
    (``hsync_common.models.sentinel``) so the P2P master behaves identically.
    """
    if not Path(dir_path).is_dir():
        return
    if ensure_sentinel(dir_path):
        log.debug(f'Created sentinel "{Path(dir_path) / HSYNCKEEP_FILENAME}"')


def cleanup_empty_dir(dir_path: str, bucket_root: str | None = None) -> None:
    """Remove *dir_path* if it is completely empty (no entries at all).

    Called after deleting a sentinel file so the directory does not linger on
    disk. The bucket root is never removed, even when empty: a peer deleting the
    root sentinel must not destroy the sync target.
    """
    if remove_empty_dir(dir_path, keep_root=bucket_root):
        log.debug(f'Removed empty directory "{dir_path}"')


def prune_empty_dirs(dir_path: str, bucket_root: str) -> None:
    """Remove *dir_path* and every ancestor it leaves empty, up to *bucket_root*.

    A file delete can leave a chain of empty directories behind, and
    ``GET …/dirs`` lists every directory on disk: keeping the shell advertises
    the folder back to the peer that deleted it, whose reconcile re-creates it
    (the folder came back while its files stayed deleted). ``remove_empty_dir``
    is the emptiness test, so a directory holding content — or nothing but a
    peer's ``.hsynckeep`` marker — stops the walk, and *bucket_root* is never
    removed.
    """
    root = Path(bucket_root)
    current = Path(dir_path)
    while current != root and root in current.parents:
        if not remove_empty_dir(str(current), keep_root=bucket_root):
            return
        log.debug(f'Removed empty directory "{current}"')
        current = current.parent


def update_file_timestamp(file_location: str, mtime: str | None = None) -> None:
    """
    Restore the file modification time.

    Accepts the timestamp as either a Unix timestamp (digit string) or an
    ISO format datetime string. Only the modification time is restored: POSIX
    ``ctime`` is not settable and writing it into ``atime`` would corrupt the
    access time, so the access time is set to ``mtime`` to keep them consistent.
    The wire ``ctime`` field sent by clients is accepted upstream but never
    applied here (POSIX cannot set it).

    Args:
        file_location: Path to the file.
        mtime: Modification time (Unix timestamp or ISO string).
    """
    if not mtime:
        return

    # Parse mtime (can be Unix timestamp or ISO format)
    _mtime = to_epoch(mtime)
    if _mtime is None:
        return

    # Clamp far-future peer-supplied timestamps through the shared rule
    # (``hsync_common.clock.clamp_incoming_raw_mtime``): the fd-based metadata
    # path applies the same bound, so a value rejected there cannot slip in here
    # (or vice versa) through a divergence in the formula.
    clamped = clamp_incoming_raw_mtime(float(_mtime))
    if clamped != _mtime:
        log.warning(f"Clamping far-future mtime ({_mtime} -> {clamped}): {file_location}")
        _mtime = clamped

    log.debug(f"Update timestamp: {file_location} (mtime={mtime})")
    # Set both access and modification time to mtime; ctime is not preservable.
    utime(file_location, (_mtime, _mtime))

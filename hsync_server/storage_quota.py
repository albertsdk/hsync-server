# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Per-account storage quota (``HSYNC_MAX_STORAGE_PER_ACCOUNT``).

The bytes a write adds are charged to the **owner** of the bucket it lands in,
summed over every bucket that owner holds, so one tenant cannot fill the volume
the other tenants share. Buckets owned by an admin account are operator storage
and are not limited.

Bucket sizes are measured by a walk (``lstat``, links never followed, a
hard-linked inode counted once) and cached for :data:`BUCKET_SIZE_TTL_S`; a publish adds its growth to the cached figure so
a burst of uploads inside the window is still counted. The quota is a policy
cap, not a hard invariant: writes already admitted concurrently can land it a
few files over, the same window the bucket-count quota has.

Consumers: ``hsync_server.api.files.upload``, ``hsync_server.api.files.streams`` and
``hsync_server.api.files.delta.apply``.
"""

from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path

from hsync_common.constants import PARTIAL_DELTA_SUFFIX, PARTIAL_DOWNLOAD_SUFFIX
from hsync_common.path_validation import is_internal_name
from hsync_common.stream_store import is_stream_staging
from hsync_common.transfer_paths import transfer_sidecar

from hsync_server.auth_store import get_auth_store
from hsync_server.config import get_buckets_path, get_max_storage_per_account
from hsync_server.constants import BACKUP_SUFFIX, UPLOAD_TEMP_PREFIX
from hsync_server.exceptions import StorageQuotaExceededError
from hsync_server.stream_sessions import stream_sessions

__all__ = [
    "BUCKET_SIZE_TTL_S",
    "enforce_storage_quota",
    "existing_size",
    "is_partial_of",
    "record_growth",
    "reset_cache",
]

# Seconds a measured bucket size is trusted before the next walk.
BUCKET_SIZE_TTL_S = 30.0

_sizes: dict[str, tuple[int, float]] = {}
_lock = threading.Lock()


def _is_resumable_partial(name: str) -> bool:
    return (
        name.endswith(PARTIAL_DOWNLOAD_SUFFIX)
        and not name.startswith(UPLOAD_TEMP_PREFIX)
        and not is_stream_staging(name)
        and not name.endswith(PARTIAL_DELTA_SUFFIX)
        and BACKUP_SUFFIX not in name
    )


def is_partial_of(path: str, destination: str) -> bool:
    """Whether *path* is the resumable partial file of *destination*."""
    return path == transfer_sidecar(destination, PARTIAL_DOWNLOAD_SUFFIX)


def _walk_size(directory: Path) -> int:
    """Total bytes of the regular files under *directory* (links not followed).

    The partial files of resumable uploads count: they outlive the request that
    wrote them. The staging of a request in flight (upload temps, delta rebuilds,
    overwrite snapshots) is skipped, and transfer sessions are added by
    :func:`enforce_storage_quota`. The skip is by reserved name
    (``is_internal_name``), which no client can upload, so a tenant cannot hide
    stored bytes behind it. A hard-linked inode is counted once.
    """
    total = 0
    seen_inodes: set[tuple[int, int]] = set()
    for dirpath, _dirnames, filenames in os.walk(directory):
        for name in filenames:
            if is_internal_name(name) and not _is_resumable_partial(name):
                continue
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if st.st_nlink > 1:
                inode = (st.st_dev, st.st_ino)
                if inode in seen_inodes:
                    continue
                seen_inodes.add(inode)
            total += st.st_size
    return total


def _bucket_size(bucket: str) -> int:
    """Cached size of *bucket*, re-measured once its entry is older than the TTL."""
    now = time.monotonic()
    with _lock:
        cached = _sizes.get(bucket)
        if cached is not None and now - cached[1] < BUCKET_SIZE_TTL_S:
            return cached[0]
    size = _walk_size(Path(get_buckets_path()) / bucket)
    with _lock:
        _sizes[bucket] = (size, now)
    return size


def existing_size(path: str) -> int:
    """Size of the regular file a write replaces (0 when absent or a link)."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    return st.st_size if stat.S_ISREG(st.st_mode) else 0


def enforce_storage_quota(bucket: str, growth: int, *, destination: str | None = None) -> None:
    """Refuse a write that would push the bucket owner's total over the quota.

    *growth* is the net bytes the write adds (new size minus the size it
    replaces). *destination* is the file being written: its own partial file is
    the write itself, so it is not counted as stored. Blocking (walks the owner's buckets on a cache miss): call it
    from a worker thread.

    Raises:
        StorageQuotaExceededError: 403, nothing written.
    """
    quota = get_max_storage_per_account()
    if quota <= 0 or growth <= 0:
        return
    store = get_auth_store()
    owner = store.get_owner(bucket)
    if owner is None or owner.role == "admin":
        return
    # Transfer sessions grow for hours before their commit: what they staged is
    # skipped by the walk but already occupies the volume.
    sessions = stream_sessions()
    used = sum(
        _bucket_size(name) + sessions.staged_bytes(name)
        for name in store.get_owned_buckets(owner.id)
    )
    if destination is not None:
        used -= existing_size(transfer_sidecar(destination, PARTIAL_DOWNLOAD_SUFFIX))
    if used + growth > quota:
        raise StorageQuotaExceededError(
            details={"quota": quota, "used": used, "requested": growth},
        )


def record_growth(bucket: str, growth: int) -> None:
    """Add a published write's net bytes to the cached bucket size."""
    with _lock:
        cached = _sizes.get(bucket)
        if cached is not None:
            _sizes[bucket] = (max(0, cached[0] + growth), cached[1])


def reset_cache() -> None:
    """Forget every measured size (tests, bucket deletion)."""
    with _lock:
        _sizes.clear()

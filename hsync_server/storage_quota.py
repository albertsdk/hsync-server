# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Per-account storage quota (``HSYNC_MAX_STORAGE_PER_ACCOUNT``).

The bytes a write adds are charged to the **owner** of the bucket it lands in,
summed over every bucket that owner holds, so one tenant cannot fill the volume
the other tenants share. Buckets owned by an admin account are operator storage
and are not limited.

Bucket sizes are measured by a walk (``lstat``, links never followed) and cached
for :data:`BUCKET_SIZE_TTL_S`; a publish adds its growth to the cached figure so
a burst of uploads inside the window is still counted. The quota is a policy
cap, not a hard invariant: writes already admitted concurrently can land it a
few files over, the same window the bucket-count quota has.

Consumers: ``hsync_server.api.files.upload`` and
``hsync_server.api.files.delta.apply``.
"""

from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path

from hsync_common.constants import PARTIAL_DELTA_SUFFIX

from hsync_server.auth_store import get_auth_store
from hsync_server.config import get_buckets_path, get_max_storage_per_account
from hsync_server.constants import UPLOAD_TEMP_PREFIX
from hsync_server.exceptions import StorageQuotaExceededError

__all__ = [
    "BUCKET_SIZE_TTL_S",
    "enforce_storage_quota",
    "existing_size",
    "record_growth",
    "reset_cache",
]

# Seconds a measured bucket size is trusted before the next walk.
BUCKET_SIZE_TTL_S = 30.0

_sizes: dict[str, tuple[int, float]] = {}
_lock = threading.Lock()


def _walk_size(directory: Path) -> int:
    """Total bytes of the regular files under *directory* (links not followed).

    In-flight write staging (upload temps, delta rebuilds) is skipped: it is the
    very growth being checked, and it is removed or published when the request
    ends. Resumable ``.part`` files persist between requests and are counted.
    """
    total = 0
    for dirpath, _dirnames, filenames in os.walk(directory):
        for name in filenames:
            if name.startswith(UPLOAD_TEMP_PREFIX) or PARTIAL_DELTA_SUFFIX in name:
                continue
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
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


def enforce_storage_quota(bucket: str, growth: int) -> None:
    """Refuse a write that would push the bucket owner's total over the quota.

    *growth* is the net bytes the write adds (new size minus the size it
    replaces). Blocking (walks the owner's buckets on a cache miss): call it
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
    used = sum(_bucket_size(name) for name in store.get_owned_buckets(owner.id))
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

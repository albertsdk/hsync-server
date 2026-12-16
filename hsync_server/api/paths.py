# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Bucket-confined path resolution and descriptor-relative metadata access.

Two access styles exist on purpose, and a caller must pick the one that matches
how the path was obtained:

* :func:`resolve_within_bucket` / :func:`require_within_bucket` /
  :func:`open_within_bucket` validate a path
  that arrived from the wire and confine it to ``buckets_path/bucket``.
* :func:`read_stat_within` / :func:`read_mode_within` / :func:`chmod_within` /
  :func:`set_mtime_within` walk a wire-supplied path with ``O_NOFOLLOW`` from the
  bucket root, so a parent swapped for a symlink cannot retarget the operation.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from hsync_common.path_validation import (
    is_valid_bucket_name,
    open_within,
    resolve_within,
)

from hsync_server.config import get_buckets_path
from hsync_server.exceptions import InvalidPathError

# Bucket-name validation is the hsync-common SSOT (``hsync_common.path_validation``);
# re-exported under the API-layer name so endpoint call sites stay unchanged.
is_valid_bucket = is_valid_bucket_name


def resolve_within_bucket(bucket: str, rel: str, *, resolve_final: bool = True) -> str | None:
    """Resolve a client-supplied relative path inside a *specific* bucket.

    The path is validated with
    :func:`hsync_common.path_validation.validate_remote_relpath` (rejecting
    traversal, absolute paths, backslashes, reserved names and internal
    engine artifacts) and confined to ``buckets_path/bucket`` — a path such
    as ``../other-bucket/x`` can never escape into a sibling bucket
    (cross-bucket confinement).

    When *resolve_final* is False the **final component is not dereferenced**:
    a symlink at the endpoint is returned as the link path, so callers that
    must treat symlinks structurally (download refuses them, delete removes
    the link itself, symlink-create replaces the link, delta-apply replaces
    the file) never operate on the target. Intermediate components are still
    fully resolved and confined, so a directory-symlink escaping the bucket
    keeps being rejected.

    Args:
        bucket: Target bucket name (already validated).
        rel: Client-supplied bucket-relative path; ``""`` and ``"."`` refer
            to the bucket root.
        resolve_final: When True (default) the returned path is fully
            resolved — the safe choice for directory targets (uploads) and
            base files (signatures/list).

    Returns:
        The confined absolute path, or ``None`` when the path is unsafe.
    """
    base = f"{get_buckets_path()}/{bucket}"
    if rel in ("", "."):
        return str(Path(base).resolve())
    return resolve_within(base, rel, resolve_final=resolve_final)


def require_within_bucket(bucket: str, rel: str, *, resolve_final: bool = True) -> str:
    """:func:`resolve_within_bucket` for an endpoint: raise ``InvalidPathError`` if unsafe.

    The error carries the client-supplied *rel* as its ``path`` detail.
    """
    resolved = resolve_within_bucket(bucket, rel, resolve_final=resolve_final)
    if resolved is None:
        raise InvalidPathError(details={"path": rel})
    return resolved


def open_within_bucket(
    bucket: str,
    rel: str,
    flags: int,
    mode: int = 0o666,
    *,
    resolve_final: bool = True,
) -> int | None:
    """
    Open a client-supplied relative path inside a *specific* bucket without a TOCTOU window.

    Like :func:`resolve_within_bucket`, the path is validated with
    :func:`hsync_common.path_validation.validate_remote_relpath` and confined to
    ``buckets_path/bucket``. Instead of returning a path string (which would be
    opened later, creating a TOCTOU symlink-swap window), this function walks
    every intermediate path component with ``O_NOFOLLOW | O_DIRECTORY`` via
    ``dir_fd``-based ``os.open`` and returns an open file descriptor for the
    final component. The caller owns the descriptor and must close it.

    When *resolve_final* is False, ``O_NOFOLLOW`` is added to the final
    component so a symlink at the endpoint is rejected — the caller can then
    use ``os.lstat`` / ``os.unlinkat`` to operate on the link itself.

    Args:
        bucket: Target bucket name (already validated).
        rel: Client-supplied bucket-relative path; ``""`` and ``"."`` refer
            to the bucket root.
        flags: ``os.O_*`` flags for the final open (e.g. ``O_RDONLY``).
        mode: Permission bits for newly created files.
        resolve_final: When True (default) the final component is opened
            normally (symlinks followed). When False, ``O_NOFOLLOW`` is added
            so a symlink endpoint is rejected.

    Returns:
        An open file descriptor, or ``None`` when the path is unsafe.
    """
    base = f"{get_buckets_path()}/{bucket}"
    if rel in ("", "."):
        try:
            return os.open(base, flags | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0), mode)
        except OSError:
            return None
    try:
        return open_within(base, rel, flags, mode, resolve_final=resolve_final)
    except OSError:
        return None


def _open_metadata_fd(bucket: str, rel: str) -> int | None:
    """Open *rel* for metadata work, whether it is readable or only writable.

    A metadata-only change must work on a file the service owns but may not read
    (``0200``) and on one it may not write (``0400``), so both modes are tried.
    The descriptor is confined to the bucket by ``open_within_bucket`` either
    way, which is what keeps a swapped parent from retargeting the operation.
    """
    for flags in (os.O_RDONLY, os.O_WRONLY):
        fd = open_within_bucket(bucket, rel, flags)
        if fd is not None:
            return fd
    return None


def read_stat_within(bucket: str, rel: str) -> os.stat_result | None:
    """``fstat`` of *rel* taken from a confined descriptor (``None`` on error)."""
    fd = _open_metadata_fd(bucket, rel)
    if fd is None:
        return None
    try:
        return os.fstat(fd)
    finally:
        os.close(fd)


def read_mode_within(bucket: str, rel: str) -> int | None:
    """Permission bits of *rel* read from a confined descriptor (``None`` on error).

    The metadata path must not stat-then-chmod a pathname: a parent swapped for
    a symlink between the two calls would apply the mode to another tree. Every
    step here walks the path with ``O_NOFOLLOW`` from the bucket root and acts on
    the descriptor.
    """
    st = read_stat_within(bucket, rel)
    return None if st is None else stat.S_IMODE(st.st_mode)


def chmod_within(bucket: str, rel: str, mode: int) -> bool:
    """Apply *mode* to *rel* through the same confined descriptor.

    Returns ``False`` when the path is unsafe or gone, so the caller reports it
    instead of silently skipping the change.
    """
    fd = _open_metadata_fd(bucket, rel)
    if fd is None:
        return False
    try:
        os.fchmod(fd, mode)
    finally:
        os.close(fd)
    return True


def set_mtime_within(bucket: str, rel: str, mtime_ns: int) -> bool:
    """Set *rel*'s modification time through the confined descriptor."""
    fd = _open_metadata_fd(bucket, rel)
    if fd is None:
        return False
    try:
        os.utime(fd, ns=(mtime_ns, mtime_ns))
    finally:
        os.close(fd)
    return True

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
API utility functions for HSYNC Server.

This module provides common utility functions used across API endpoints,
including path validation, SHA-256 computation, and file permission handling.
"""

import os
import stat
from asyncio import to_thread
from pathlib import Path
from urllib.parse import quote

from fastapi import Request
from hsync_common.disk import check_free_space
from hsync_common.path_validation import (
    is_valid_bucket_name,
    open_within,
    resolve_within,
)
from hsync_common.permissions import (
    apply_remote_permissions,
)
from hsync_common.permissions import get_permissions as _read_permissions
from loguru import logger as log

from hsync_server.config import get_buckets_path, get_settings
from hsync_server.exceptions import (
    FileTooLargeError,
    InsufficientStorageError,
    ValidationError,
)


def build_content_disposition(filename: str) -> str:
    """
    Build an RFC 6266 ``Content-Disposition`` value for a download *filename*.

    HTTP header values are encoded as latin-1, so a filename containing any
    character outside that repertoire (e.g. ``č``, ``ł``, CJK) cannot be placed
    verbatim in a quoted ``filename=`` parameter: doing so raises
    ``UnicodeEncodeError`` while the response headers are serialized and turns
    the download into a 500. Non-ASCII names are therefore emitted with the
    ``filename*=utf-8''<pct-encoded>`` form, which is exactly what Starlette's
    :class:`~starlette.responses.FileResponse` does for the identity branch —
    keeping both download branches consistent. Pure-ASCII names keep the plain
    quoted form.

    Args:
        filename: Filename to advertise (a bare basename, not a path).

    Returns:
        The header value, e.g. ``attachment; filename="report.txt"`` or
        ``attachment; filename*=utf-8''dati-%C4%8D``.
    """
    quoted = quote(filename)
    if quoted != filename:
        return f"attachment; filename*=utf-8''{quoted}"
    return f'attachment; filename="{filename}"'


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


# -----------------------------------------------------------------------------
# Permission and metadata helpers
# -----------------------------------------------------------------------------
# Two families exist on purpose, and a caller must pick the one that matches how
# the path was obtained:
#   * ``set_permissions`` / ``set_directory_permissions`` / ``get_permissions``
#     take an **absolute path the server resolved itself** (a publish
#     destination, a moved tree, a delta temp). There is no wire-supplied name
#     left for an attacker to swap.
#   * ``read_stat_within`` / ``read_mode_within`` / ``chmod_within`` /
#     ``set_mtime_within`` take ``(bucket, rel)`` and walk the path with
#     ``O_NOFOLLOW`` from the bucket root, for a path that arrived from the wire:
#     a parent swapped for a symlink cannot retarget the operation.
# Anything the client named goes through the ``*_within`` family.


async def get_permissions(obj_path: str) -> str:
    """
    Get the file permissions as a canonical octal string.

    Use when: the path is server-owned (see the contract above).

    Args:
        obj_path: Path to the file or directory.

    Returns:
        Octal permission string (e.g., '644').
    """
    return await to_thread(_read_permissions, obj_path)


async def set_permissions(file_path: str, permissions: str) -> None:
    """
    Set file permissions from a canonical octal string.

    Parses an octal permission string (e.g., '664') and applies the
    corresponding numeric mode to the file. The value comes from a remote
    peer, so special bits (setuid/setgid/sticky) are always stripped: a
    synced file must never become a setuid executable on this host.

    Use when: the path is server-owned. For a client-supplied path use
    :func:`chmod_within`, which cannot be retargeted by a swapped parent.

    Args:
        file_path: Path to the file.
        permissions: Octal permission string (e.g., '644').
    """
    log.debug(f'Set permissions: "{file_path}" ({permissions})')
    await to_thread(apply_remote_permissions, file_path, permissions)


async def set_directory_permissions(dir_path: str, permissions: str) -> None:
    """Set directory permissions without making bucket storage inaccessible.

    Directory permissions come from clients as an octal string (for example
    ``755``).  The server must always keep owner rwx access on bucket
    directories so that it can traverse, update and back up its own storage
    tree. Special bits (setuid/setgid/sticky) are stripped first, as the
    value is supplied by a remote peer.

    Use when: the directory is server-owned (a move destination, a restored
    tree). A client-named file uses the ``*_within`` family.
    """
    log.debug(f'Set directory permissions: "{dir_path}" ({permissions})')
    await to_thread(apply_remote_permissions, dir_path, permissions, directory=True)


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


def enforce_size_cap(total_bytes: int, max_size: int, *, label: str = "File") -> None:
    """Raise :class:`FileTooLargeError` when *total_bytes* exceeds a cap.

    Shared by the full-upload and delta-apply paths so the anti-DoS size cap
    cannot drift between them. A non-positive cap means "unlimited".
    """
    if max_size > 0 and total_bytes > max_size:
        raise FileTooLargeError(
            message=f"{label} exceeds maximum allowed size of {max_size} bytes",
            details={"max_size": max_size, "size": total_bytes},
        )


def enforce_declared_size_cap(total_bytes: int, declared_size: int) -> None:
    """Reject a body that grows past the size the client declared.

    The free-space reservation and the size cap in ``_validate_upload_metadata``
    are taken from the declared ``size``; a body that keeps streaming after that
    point would consume capacity the operator never reserved (and, once the
    checksum matches, could be published larger than declared). Shared by the
    new-upload and resumable paths so the bound cannot drift.

    A non-positive *declared_size* disables the bound (size unknown).
    """
    if declared_size > 0 and total_bytes > declared_size:
        raise ValidationError(
            message="Upload body exceeds the declared size",
            details={"declared_size": declared_size, "received_size": total_bytes},
        )


def ensure_disk_space(incoming_size: int) -> None:
    """Reject an incoming write that would break the free-space reserve.

    Shared by the full-upload and delta-apply paths so the anti-exhaustion
    guard cannot drift between them; the rule itself comes from
    ``hsync_common.disk.check_free_space`` (same formula as the client). The
    reserve is read in bytes from ``Settings.min_free_disk_space``, whose
    operator-facing form is a size string (``HSYNC_MIN_FREE_DISK_SPACE=500MB``).
    A non-positive reserve disables the check; a ``disk_usage`` failure
    (unreadable path) is a warning, not a rejection.

    Raises:
        InsufficientStorageError: When free space is below reserve + *size*.
    """
    space = check_free_space(
        get_buckets_path(),
        reserve_bytes=get_settings().min_free_disk_space,
        incoming_bytes=incoming_size,
    )
    if space.error is not None:
        log.warning(f"Could not check disk space: {space.error}")
        return
    if not space.ok:
        raise InsufficientStorageError(
            message=(
                f"Insufficient storage: {space.free_mb} MB available, "
                f"{space.required_mb} MB required"
            ),
            details={
                "available_bytes": space.free_bytes,
                "required_bytes": space.required_bytes,
            },
        )


async def read_request_body_capped(request: Request, max_bytes: int) -> bytes:
    """Read a request body without ever buffering more than *max_bytes*.

    Streams the body and raises as soon as the running total crosses the cap, so
    an oversized — or chunked, length-less — request is never fully
    materialised in memory first. A ``Content-Length`` over the cap is rejected
    before reading a single byte.

    Raises:
        ValidationError: When the declared or streamed body exceeds the cap.
    """
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            declared_size = int(declared)
        except ValueError:
            declared_size = None
        if declared_size is not None and declared_size > max_bytes:
            raise ValidationError(
                message="Request body too large",
                details={"max_size": max_bytes, "declared_size": declared_size},
            )

    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > max_bytes:
            raise ValidationError(
                message="Request body too large",
                details={"max_size": max_bytes, "received_size": len(body)},
            )
    return bytes(body)

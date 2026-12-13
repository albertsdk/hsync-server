# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Admission limits shared by the upload, delta-apply and body-reading paths.

Keeping the size caps and the free-space guard in one module is what stops the
anti-DoS bounds from drifting between the full-upload and delta paths.
"""

from __future__ import annotations

from hsync_common.disk import check_free_space
from loguru import logger as log

from hsync_server.config import get_buckets_path, get_settings
from hsync_server.exceptions import (
    FileTooLargeError,
    InsufficientStorageError,
    ValidationError,
)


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

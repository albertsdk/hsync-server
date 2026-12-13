# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Metadata-only permission endpoint for HSYNC Server.

The full-post upload endpoint and this module share the metadata-only
logic through :func:`apply_metadata_to_existing_file`: both apply a remote
``chmod`` and/or ``touch`` when the content hash already matches and
re-broadcast a causal ``modified`` event, but only this endpoint does it
WITHOUT any file payload crossing the wire. Clients use it for pure metadata
convergence (no bytes are re-read or re-sent).
"""

import asyncio
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from hsync_common.clock import clamp_incoming_raw_mtime, correct_mtime
from hsync_common.constants import MTIME_PROPAGATION_TOLERANCE_SECONDS
from hsync_common.hashing import compute_sha256_async, is_sha256_hex, verify_sha256_digest
from hsync_common.ids import is_valid_cid
from hsync_common.models.event import Event, EventName
from hsync_common.models.file import File as LocalFile
from hsync_common.models.file import is_hidden_file
from hsync_common.models.version import decode_wire_vclock
from hsync_common.path_validation import is_internal_name, is_valid_filename
from hsync_common.permissions import is_valid_octal_permissions, sanitize_remote_permissions
from hsync_common.protocol.rest import REST_FILES_PERMISSIONS_SUFFIX, rest_bucket_template
from loguru import logger as log

from hsync_server.api.authz import bucket_path, check_bucket_access
from hsync_server.api.connection_manager import bucket_manager
from hsync_server.api.paths import (
    chmod_within,
    read_mode_within,
    read_stat_within,
    resolve_within_bucket,
    set_mtime_within,
)
from hsync_server.auth import AuthContext, verify_api_key
from hsync_server.constants import ActionLabel
from hsync_server.exceptions import (
    ConflictError,
    InvalidFilenameError,
    InvalidPathError,
    InvalidPermissionFormatError,
    ValidationError,
)
from hsync_server.hashes import get_sha256_hash, set_sha256_hash
from hsync_server.rate_limiter import RATE_LIMIT_DEFAULT, limiter
from hsync_server.routers import auth_router
from hsync_server.versions import record_version, server_version_info


def _apply_mtime(bucket: str, relpath: str, file_location: str, target: int) -> bool:
    """Converge the file mtime to *target* when it diverges beyond tolerance.

    The utime pass changes the mtime_ns the hash cache keys on, so the
    (unchanged) digest is preserved and re-stored, keeping the next same-SHA
    upload on the dup-skip path. The change is applied through a confined
    descriptor, so a parent swapped for a symlink cannot retarget the touch.
    Returns True when the mtime was rewritten.
    """
    st = read_stat_within(bucket, relpath)
    if st is None:
        return False
    # Keep the far-future guard the path-based ``update_file_timestamp`` applied:
    # a peer-supplied mtime must never win every tie-break (ADR-0023).
    target = int(clamp_incoming_raw_mtime(target))
    current_mtime = int(st.st_mtime)
    if abs(current_mtime - target) <= MTIME_PROPAGATION_TOLERANCE_SECONDS:
        return False
    cached_hash = get_sha256_hash(file_location)
    if not set_mtime_within(bucket, relpath, target * 1_000_000_000):
        return False
    if cached_hash:
        set_sha256_hash(file_location, cached_hash)
    return True


async def apply_metadata_to_existing_file(
    *,
    bucket: str,
    relpath: str,
    file_location: str,
    cid: str,
    permissions: str,
    mtime: int = 0,
    raw_mtime: int = 0,
    vclock: dict[str, int] | None = None,
    version_id: str | None = None,
) -> bool:
    """Apply a content-unchanged metadata change (mode and/or mtime) to a file.

    Contracts:
    - *permissions* comes from a remote peer, so it is sanitized (special
      setuid/setgid/sticky bits are stripped) and validated. The comparison
      is against the stored file's *canonical* octal mode.
    - *mtime* is a peer-supplied corrected Unix timestamp, applied only when it
      diverges from the stored mtime by more than
      :data:`MTIME_PROPAGATION_TOLERANCE_SECONDS` (a plain ``touch``). The
      far-future clamp inside :func:`update_file_timestamp` guards abuse.
    - *raw_mtime* is the fallback for a peer with no measured clock: it cannot
      express a corrected time, so it sends the raw on-disk value, applied
      verbatim (clamped) and stored with its corrected equivalent so trusted
      clients keep ordering it consistently.
    - When either diverges, the change is applied and a causal ``modified``
      event carrying the stored file metadata (STILL with its unchanged content
      hash, joined version store clock) is re-broadcast to the other connected
      clients. Returns ``True``.
    - When identical content already has identical metadata, nothing is touched
      and ``False`` is returned (the caller keeps its legacy 409).
    """
    changed = False
    if permissions and is_valid_octal_permissions(permissions):
        sanitized = sanitize_remote_permissions(permissions)
        current_mode = await asyncio.to_thread(read_mode_within, bucket, relpath)
        if current_mode is None:
            return False
        if f"{current_mode:03o}" != sanitized:
            if not await asyncio.to_thread(chmod_within, bucket, relpath, int(sanitized, 8)):
                return False
            changed = True
    if mtime > 0:
        if _apply_mtime(bucket, relpath, file_location, mtime):
            changed = True
    elif raw_mtime > 0:
        clamped_raw = int(clamp_incoming_raw_mtime(raw_mtime))
        if _apply_mtime(bucket, relpath, file_location, clamped_raw):
            changed = True
            # Store the corrected equivalent so the listing's version advertises
            # a value a trusted client can order against.
            mtime = correct_mtime(clamped_raw)
    # A metadata-only change must reach the other connected clients:
    # re-emit the (unchanged) file as a `modified` event so they apply
    # just the metadata (their content dedup sees the same hash).
    if changed:
        # One validated path for this whole block: ``bucket_path`` refuses a
        # malformed name with the same 400 the REST gate raises.
        bucket_directory = str(bucket_path(bucket))
        # Record the metadata change as a real causal version. Without this the
        # version store keeps the old corrected mtime and clock, so every later
        # sync re-detects the divergence and re-sends the metadata (churn) and
        # the listing advertises stale metadata. The content hash is unchanged.
        record_version(
            bucket,
            bucket_directory,
            file_location,
            base_hash=get_sha256_hash(file_location) or "",
            vclock=vclock,
            version_id=version_id,
            origin_cid=cid or None,
            corrected_mtime=mtime,
        )
        # Kept synchronous ON PURPOSE: offloading File.get would let a
        # same-path upload interleave and broadcast its generation under this
        # request's CID. The metadata-only convergence path is rare, so the
        # pre-existing loop hold is the safer trade-off.
        src = None if is_hidden_file(file_location) else LocalFile.get(file_location)
        if src is not None:
            src.version = server_version_info(bucket, bucket_directory, file_location)
        if src:
            manager = bucket_manager.get_manager(bucket)
            await manager.send_message(
                Event(cid, bucket_directory, bucket, EventName.modified, src)
            )
    return changed


def _parse_wire_vclock(vclock: str) -> dict[str, int] | None:
    """Decode an optional wire vector clock, or ``None`` when absent.

    A non-object clock is a 400; non-integer and boolean entries are dropped,
    matching the effective-clock semantics the arbitration matrix expects.
    """
    if not vclock:
        return None
    raw_vclock = decode_wire_vclock(vclock)
    if not isinstance(raw_vclock, dict):
        raise ValidationError(message="Invalid vclock JSON", details={"vclock": vclock})
    return {
        str(k): int(v)
        for k, v in raw_vclock.items()
        if isinstance(v, int) and not isinstance(v, bool)
    }


async def _guard_expected_content(
    *, bucket: str, filename: str, file_location: str, expected_sha256: str
) -> None:
    """Raise 400/409 unless the path still holds the declared content.

    The caller reached the metadata branch because its content matched the
    listing; if the path no longer holds that content (a concurrent upload),
    applying the mode/mtime would touch bytes nobody saw. A malformed
    declaration is a 400; a content change is a 409 so the caller falls back to
    the ordinary upload path, which resolves the content first.
    """
    if not expected_sha256:
        return
    if not is_sha256_hex(expected_sha256):
        raise ValidationError(message="Invalid expected_sha256", details={"filename": filename})
    current_sha = get_sha256_hash(file_location)
    if not current_sha:
        # Cold cache: hash off the loop rather than on it.
        current_sha = await compute_sha256_async(file_location)
    if not current_sha or not verify_sha256_digest(expected_sha256.lower(), current_sha):
        raise ConflictError(
            message="File content changed; metadata not applied",
            details={"bucket": bucket, "filename": filename},
        )


@auth_router.patch(rest_bucket_template(REST_FILES_PERMISSIONS_SUFFIX))
@limiter.limit(RATE_LIMIT_DEFAULT)
async def patch_file_permissions(
    request: Request,  # Required by rate limiter
    bucket: str,
    ctx: Annotated[AuthContext, Depends(verify_api_key)],
    filename: str,
    permissions: str,
    cid: str = "",
    mtime: int = 0,
    raw_mtime: int = 0,
    vclock: str = "",
    version_id: str = "",
    expected_sha256: str = "",
) -> JSONResponse:
    """
    Apply a content-unchanged metadata change to an existing file (no payload).

    Optimized branch of the upload same-SHA path: the client declares the
    filename (bucket-relative), the expected permissions, an optional corrected
    ``mtime``, the content hash it believes the path still holds and its CID;
    the server sanitizes/applies what diverges and re-broadcasts a ``modified``
    event to the other connected clients. No file bytes cross the wire. Both a
    chmod and a plain ``touch`` (same content, newer mtime) converge through
    this route.

    Args:
        bucket: Target bucket name.
        filename: Bucket-relative path of the existing file.
        permissions: Octal permission string (e.g., '644'). Special bits
            (setuid/setgid/sticky) are stripped (remote-supplied).
        cid: Client ID for event attribution (validated, optional).
        mtime: Corrected Unix mtime to propagate (0 = leave unchanged).
        raw_mtime: Raw Unix mtime from a clock-free peer, applied verbatim
            (clamped) when no corrected ``mtime`` is supplied (0 = none).
        vclock: JSON-encoded effective vector clock of the sender ("" = none).
        version_id: Effective version id of the sender ("" = none).
        expected_sha256: Optional guard. The caller only reached this branch
            because its content matched the listing; when the path no longer
            holds that content a concurrent write happened, so the metadata is
            NOT applied and the caller falls back to the ordinary upload path.

    Returns:
        JSON response: 200 on metadata updated, 404 when the file does
        not exist.

    Raises:
        InvalidBucketNameError: If bucket name is invalid.
        InvalidPathError: If path escapes the bucket.
        InvalidPermissionFormatError: If permission format is invalid.
        InvalidFilenameError: If the basename is forbidden or reserved.
        ValidationError: If the declared CID or checksum is malformed.
        ConflictError: If the path's content no longer matches the declaration.
    """
    check_bucket_access(bucket, ctx)

    name = Path(filename).name or ""
    if not is_valid_filename(name) or is_internal_name(name):
        raise InvalidFilenameError(details={"filename": filename})

    file_location = resolve_within_bucket(bucket, filename)
    if file_location is None:
        raise InvalidPathError(details={"path": filename})

    if cid and not is_valid_cid(cid):
        raise ValidationError(message="Invalid client ID format", details={"cid": cid})

    if permissions and not is_valid_octal_permissions(permissions):
        raise InvalidPermissionFormatError(details={"permissions": permissions})

    parsed_vclock = _parse_wire_vclock(vclock)

    if not Path(file_location).exists():
        return JSONResponse(
            status_code=404,
            content={
                "info": "File not found",
                "file": f"{bucket}/{filename}",
            },
        )

    await _guard_expected_content(
        bucket=bucket,
        filename=filename,
        file_location=file_location,
        expected_sha256=expected_sha256,
    )

    changed = await apply_metadata_to_existing_file(
        bucket=bucket,
        relpath=filename,
        file_location=file_location,
        cid=cid,
        permissions=permissions,
        mtime=max(0, int(mtime)),
        raw_mtime=max(0, int(raw_mtime)),
        vclock=parsed_vclock,
        version_id=version_id or None,
    )
    if changed:
        log.info(
            f'{ActionLabel.PERMISSION} Metadata updated: "{bucket}/{filename}" '
            f"({sanitize_remote_permissions(permissions)}, "
            f"mtime={max(0, int(mtime)) or max(0, int(raw_mtime))})"
        )
        return JSONResponse(
            status_code=200,
            content={
                "info": "Metadata updated",
                "file": f"{bucket}/{filename}",
            },
        )
    return JSONResponse(
        status_code=200,
        content={
            "info": "Metadata already current",
            "file": f"{bucket}/{filename}",
        },
    )

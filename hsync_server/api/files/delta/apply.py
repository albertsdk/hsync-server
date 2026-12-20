# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Delta apply endpoint (upload delta): rebuild a file from client instructions.

The client uploads ``multipart/form-data`` with the bucket-relative ``path``,
a JSON ``metadata`` part (delta instructions + expected hashes) and the
binary literal payload. The server:

1. verifies ``base_sha256`` against the current file (409 on race),
2. validates every op against base/literal bounds and total coverage (422),
3. rebuilds into a ``.delta.part`` sibling and verifies the final SHA-256
   (422 on mismatch — the file is never corrupted in place),
4. atomically renames, then updates hash cache, tombstones and broadcasts the
   ``modified`` event — the same post-conditions as a full upload.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from os import remove, replace
from pathlib import Path
from shutil import copy2
from typing import Annotated, Any

import zstandard as zstd
from aiofiles.ospath import isfile
from aiofiles.tempfile import NamedTemporaryFile
from fastapi import Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse
from hsync_common.clock import parse_incoming_corrected_mtime
from hsync_common.constants import (
    DELTA_MAX_LITERAL_SIZE,
    HISTORY_REASON_OVERWRITE,
    PARTIAL_DELTA_SUFFIX,
)
from hsync_common.deletions import covered_by_tree_delete
from hsync_common.delta import (
    MISMATCH_HASH,
    DeltaError,
    ReconstructionMismatch,
    reconstruct_and_verify,
)
from hsync_common.format import format_duration
from hsync_common.ids import is_valid_cid
from hsync_common.models.arbitration import conflicted_copy_name
from hsync_common.models.delta import (
    DeltaApplyInstructions,
    DeltaMetadataField,
    DeltaOp,
    InvalidDeltaMetadata,
    parse_delta_apply_instructions,
    validate_op_bounds,
)
from hsync_common.models.event import Event, EventName
from hsync_common.models.version import decode_wire_vclock, relpath_in_bucket
from hsync_common.permissions import is_valid_octal_permissions
from hsync_common.protocol.rest import REST_DELTA_APPLY_SUFFIX, rest_bucket_template
from hsync_common.time_utils import conflict_timestamp
from hsync_common.transfer_paths import transfer_sidecar
from loguru import logger as log

from hsync_server.api.connection_manager import bucket_manager
from hsync_server.api.file_utils import update_file_timestamp
from hsync_server.api.files._conflicts import (
    ConflictRejection,
    arbitrated_growth,
    plan_conflict_rejection,
)
from hsync_server.api.files.delta._util import delta_preflight
from hsync_server.api.files.upload import _flush_to_disk
from hsync_server.api.files.version_publish import record_published_version
from hsync_server.api.fs_metadata import set_permissions
from hsync_server.api.limits import enforce_size_cap, ensure_disk_space
from hsync_server.api.paths import require_within_bucket
from hsync_server.arbitration import (
    ArbitrationOutcome,
    ArbitrationResult,
    arbitrate_upload,
)
from hsync_server.auth import AuthContext, verify_api_key
from hsync_server.compression import decompress_file_to_file
from hsync_server.config import get_buckets_path, get_max_upload_size
from hsync_server.constants import STAGING_SPACE_CHECK_BYTES
from hsync_server.exceptions import (
    ConflictError,
    ConflictLostError,
    InsufficientStorageError,
    InvalidBucketNameError,
    InvalidPathError,
    StorageQuotaExceededError,
    SupersededError,
    UploadError,
    ValidationError,
)
from hsync_server.exceptions import (
    FileNotFoundError as HSyncFileNotFoundError,
)
from hsync_server.file_lock_manager import get_file_lock_manager
from hsync_server.hashes import get_or_compute_sha256, get_sha256_hash
from hsync_server.history import capture_file
from hsync_server.metrics import (
    record_bytes_saved,
    record_delta_transfer,
    record_transfer_duration,
)
from hsync_server.rate_limiter import RATE_LIMIT_DELTA, limiter
from hsync_server.routers import auth_router
from hsync_server.storage_quota import enforce_storage_quota, existing_size, record_growth
from hsync_server.tombstones import (
    MarkerSnapshot,
    deletion_marker_snapshot,
    destination_mutation_since,
)


def _unprocessable(detail: str, **extra: Any) -> JSONResponse:
    """422 response for malformed instructions or failed verification."""
    return JSONResponse(status_code=422, content={"detail": detail, **extra})


def _delta_ok(sha256: str, size: int, resolution: str) -> JSONResponse:
    """200 response of an applied (or already satisfied) delta."""
    return JSONResponse(
        status_code=200,
        content={"status": "ok", "sha256": sha256, "size": size, "resolution": resolution},
    )


def _record_delta_upload(start_time: float, status: str) -> None:
    """Record a delta upload outcome and its total duration."""
    record_delta_transfer("upload", status)
    record_transfer_duration("upload", "total", time.time() - start_time)


_DELTA_META_ERRORS: dict[DeltaMetadataField, str] = {
    "sha256": "Invalid SHA-256 in delta metadata",
    "new_size": "Invalid new_size in delta metadata",
    "payload_size": "Invalid payload_size in delta metadata",
    "ops": "Invalid ops in delta metadata",
}


@dataclass(frozen=True, slots=True)
class _DeltaRequest:
    """The validated ``metadata`` part of a delta apply."""

    instructions: DeltaApplyInstructions
    cid: str
    permissions: str | None
    compressed: bool
    mtime: str
    version_id: str
    # The causal clock travels as a JSON *string* (same wire contract as the
    # full upload form field): ``parse_vclock`` only accepts a dict, so the raw
    # string would silently yield an empty clock and mark every delta
    # "superseded" by the stored version.
    vclock: object
    corrected_mtime: int


def _parse_delta_request(raw: str) -> _DeltaRequest:
    """Parse and validate the JSON ``metadata`` part (raises ``ValidationError``)."""
    try:
        meta = json.loads(raw)
    except ValueError as exc:
        raise ValidationError(message="Invalid delta metadata JSON") from exc
    if not isinstance(meta, dict):
        raise ValidationError(message="Invalid delta metadata shape")
    try:
        instructions = parse_delta_apply_instructions(meta)
    except InvalidDeltaMetadata as exc:
        raise ValidationError(message=_DELTA_META_ERRORS[exc.field]) from None
    cid = meta.get("cid", "delta")
    if not is_valid_cid(cid):
        raise ValidationError(message="Invalid client ID format", details={"cid": cid})
    permissions = meta.get("permissions")
    if permissions and not is_valid_octal_permissions(permissions):
        raise ValidationError(
            message="Invalid permission format", details={"permissions": permissions}
        )
    return _DeltaRequest(
        instructions=instructions,
        cid=cid,
        permissions=permissions,
        compressed=meta.get("compressed") is True,
        mtime=str(meta.get("mtime") or ""),
        version_id=str(meta.get("version_id") or ""),
        vclock=decode_wire_vclock(meta.get("vclock")),
        corrected_mtime=parse_incoming_corrected_mtime(meta.get("corrected_mtime")),
    )


@dataclass(frozen=True, slots=True)
class _DeltaTarget:
    """The base file of a delta apply, snapshotted before the body streams."""

    file_location: str
    bucket_root: str
    dest_existed: bool
    dest_marker: MarkerSnapshot | None


async def _resolve_delta_target(bucket: str, path: str) -> _DeltaTarget:
    """Resolve the base file and snapshot it before the body streams.

    The final component is NOT dereferenced: the base file is read and then
    replaced atomically. A symlink at the endpoint is a structural entry that a
    delta cannot patch (no analogue does — rsync/git recreate links, never patch
    them); it is refused explicitly so the rebuild can never turn a link into a
    regular file. The snapshot lets the final move refuse a destination that was
    deleted, renamed away or recreated while the delta ran (same contract as the
    client/P2P gates).
    """
    file_location = require_within_bucket(bucket, path, resolve_final=False)
    # A delta writes the destination: refuse it while a recursive delete owns
    # the tree (see hsync_common.deletions).
    if covered_by_tree_delete(file_location):
        log.debug(
            f"[TREE-DELETE] Refused a delta apply inside an in-flight delete: {file_location}"
        )
        raise ConflictError(
            message="Path is being deleted",
            details={"bucket": bucket, "filename": path},
        )
    if Path(file_location).is_symlink():
        raise ValidationError(
            message="Delta apply does not support symlink paths",
            details={"path": path},
        )
    if not await isfile(file_location):
        raise HSyncFileNotFoundError(details={"bucket": bucket, "filename": path})
    bucket_root = f"{get_buckets_path()}/{bucket}"
    return _DeltaTarget(
        file_location=file_location,
        bucket_root=bucket_root,
        dest_existed=Path(file_location).exists(),
        dest_marker=deletion_marker_snapshot(bucket, bucket_root, file_location),
    )


async def _check_base(
    file_location: str,
    instructions: DeltaApplyInstructions,
    *,
    path: str,
    start_time: float,
) -> JSONResponse | None:
    """Answer early when the base is not the one the client diffed against.

    Must run under the per-file lock (TOCTOU). A base that already holds the
    target content is an idempotent success (a concurrent upload/apply stored
    it), not a spurious 409; any other moved base is a 409.
    """
    current_base = await get_or_compute_sha256(file_location)
    if current_base == instructions.new_sha256:
        record_delta_transfer("upload", "already_applied")
        log.info(f"Delta apply already satisfied for {path} ({instructions.new_size} bytes)")
        return _delta_ok(instructions.new_sha256, instructions.new_size, "already_applied")
    if current_base != instructions.base_sha256:
        log.info(f"Delta apply rejected (base changed): {file_location}")
        _record_delta_upload(start_time, "rejected")
        return JSONResponse(
            status_code=409,
            content={
                "detail": "base_file_changed",
                "expected_base_sha256": instructions.base_sha256,
                "actual_base_sha256": current_base,
            },
        )
    return None


async def _park_literal_payload(
    file: UploadFile, file_location: str, *, compressed: bool
) -> tuple[str, int]:
    """Stream the literal payload to a temp sibling; return ``(path, size)``.

    The temp is removed before an error propagates, so the caller never has to
    track a file it was not handed; a compressed payload is decompressed in place
    under the same anti-bomb cap.
    """
    file_directory = str(Path(file_location).parent)
    literal_tmp: str | None = None
    decompressed_tmp: str | None = None
    try:
        async with NamedTemporaryFile(
            delete=False, dir=file_directory, prefix=".hsync-delta-lit-"
        ) as tmp:
            literal_tmp = str(tmp.name)
            total = 0
            since_check = 0
            while chunk := await file.read(8192):
                total += len(chunk)
                if total > DELTA_MAX_LITERAL_SIZE:
                    raise ValidationError(
                        message="Literal payload exceeds maximum size",
                        details={"max": DELTA_MAX_LITERAL_SIZE},
                    )
                # The literal is itself staging that the preflight (sized for the
                # rebuild output) does not cover; reserve it as it grows. statvfs
                # already sees the bytes written so far, so reserving the next
                # slab keeps the operator reserve intact.
                pending = since_check + len(chunk)
                if pending >= STAGING_SPACE_CHECK_BYTES:
                    ensure_disk_space(pending)
                    pending = 0
                await tmp.write(chunk)
                since_check = pending
            await _flush_to_disk(tmp)
        literal_size = total
        if compressed:
            # Anti decompression-bomb: expansion is hard-capped.
            decompressed_tmp = f"{literal_tmp}.decompressed"
            try:
                literal_size = await asyncio.to_thread(
                    decompress_file_to_file,
                    literal_tmp,
                    decompressed_tmp,
                    DELTA_MAX_LITERAL_SIZE,
                    ensure_disk_space,
                )
            except zstd.ZstdError as exc:
                raise ValidationError(message=f"Invalid compressed payload: {exc}") from exc
            replace(decompressed_tmp, literal_tmp)
            decompressed_tmp = None
        return literal_tmp, literal_size
    except BaseException:
        # On any failure remove every temp we created (a partial ``.decompressed``
        # is otherwise left behind in the bucket on a bad compressed payload).
        for leftover in (literal_tmp, decompressed_tmp):
            if leftover is not None:
                Path(leftover).unlink(missing_ok=True)
        raise


def _rebuild_from_literal(
    file_location: str,
    ops: list[DeltaOp],
    literal_path: str,
    target: str,
    new_sha256: str,
    new_size: int,
) -> str:
    """Rebuild *target* from the base and the parked literal; return its SHA-256.

    Verifies hash and size in the shared helper (one implementation for server,
    LAN master and client download).
    """
    with open(literal_path, "rb") as literal_stream:
        return reconstruct_and_verify(
            file_location,
            ops,
            literal_stream,
            target,
            expected_sha256=new_sha256,
            expected_size=new_size,
        )


def _arbitrate_delta(
    bucket: str, target: _DeltaTarget, request: _DeltaRequest, rebuilt_sha256: str
) -> ArbitrationResult:
    """Arbitrate the rebuilt version against the stored one (ADR-0022)."""
    return arbitrate_upload(
        bucket=bucket,
        relpath=relpath_in_bucket(target.file_location, target.bucket_root) or "",
        incoming_hash=rebuilt_sha256,
        incoming_vclock_raw=request.vclock,
        incoming_version_id=request.version_id,
        incoming_origin_cid=request.cid,
        disk_hash=get_sha256_hash(target.file_location),
        incoming_corrected_mtime=request.corrected_mtime,
    )


def _raise_on_delta_conflict(rejection: ConflictRejection | None, part_path: str) -> None:
    """Raise the conflict error for a rejected delta, parking/removing the artifact.

    The caller's cleanup is guarded by an existence check, so the ``.delta.part``
    path it holds need not be reset here.
    """
    if rejection is None:
        return
    if rejection.conflicted_path is not None:
        # Preserve the incoming bytes under the FINAL path name: the `.delta.part`
        # artifact must never leak into the synced tree (ADR-0021 canonical
        # `<stem>_conflicted_copy_…`).
        replace(part_path, rejection.conflicted_path)
    elif part_path and Path(part_path).exists():
        remove(part_path)
    raise rejection.error


async def _publish_delta(
    *,
    bucket: str,
    path: str,
    target: _DeltaTarget,
    request: _DeltaRequest,
    delta_result: ArbitrationResult,
    part_path: str,
    rebuilt_sha256: str,
    literal_size: int,
    rebuild_duration: float,
    start_time: float,
) -> JSONResponse:
    """Publish a verified delta rebuild: timestamps, atomic rename, cache, event."""
    file_location = target.file_location
    new_size = request.instructions.new_size
    if (
        delta_result.outcome is ArbitrationOutcome.accepted_conflict_won
        and Path(file_location).exists()
    ):
        ts = conflict_timestamp()
        conflicted = conflicted_copy_name(file_location, delta_result.loser_cid, ts)
        # Preserve the previous (losing) content before overwriting.
        copy2(file_location, conflicted)
        log.warning(
            f"Delta conflict on {path}: previous version preserved as {Path(conflicted).name}"
        )
    update_file_timestamp(part_path, request.mtime)
    if request.permissions:
        await set_permissions(part_path, request.permissions)
    if destination_mutation_since(
        bucket, target.bucket_root, file_location, target.dest_existed, target.dest_marker
    ):
        log.info(f"Delta apply rejected (destination changed): {file_location}")
        return JSONResponse(status_code=409, content={"detail": "destination_changed"})
    # Preserve the content this publish replaces (ADR-0057).
    await asyncio.to_thread(
        capture_file,
        bucket,
        file_location,
        bucket_dir=target.bucket_root,
        reason=HISTORY_REASON_OVERWRITE,
        cid=request.cid,
    )
    replace(part_path, file_location)
    src = await record_published_version(
        bucket=bucket,
        local_bucket=target.bucket_root,
        file_location=file_location,
        base_hash=rebuilt_sha256,
        version_id=request.version_id or None,
        origin_cid=request.cid,
        arbitration=delta_result,
    )
    if src:
        manager = bucket_manager.get_manager(bucket)
        await manager.send_message(
            Event(request.cid, target.bucket_root, bucket, EventName.modified, src)
        )
    record_delta_transfer("upload", "success")
    record_transfer_duration("upload", "apply", rebuild_duration)
    record_transfer_duration("upload", "total", time.time() - start_time)
    # Bytes saved = new file size - literal size (what was actually uploaded)
    record_bytes_saved("upload", max(0, new_size - literal_size))
    log.info(
        f"Delta apply completed for {path} ({new_size} bytes) "
        f"{format_duration(time.time() - start_time, subsecond=True)}"
    )
    return _delta_ok(rebuilt_sha256, new_size, delta_result.outcome.value)


@auth_router.post(rest_bucket_template(REST_DELTA_APPLY_SUFFIX))
@limiter.limit(RATE_LIMIT_DELTA)
async def delta_apply(
    request: Request,  # Required by rate limiter
    bucket: str,
    ctx: Annotated[AuthContext, Depends(verify_api_key)],
    path: str = Form(...),
    metadata: str = Form(...),
    file: UploadFile = File(...),
) -> JSONResponse:
    """Apply a client-computed delta to the server-side base file."""
    start_time, refusal = delta_preflight(bucket, ctx)
    if refusal is not None:
        return refusal

    literal_tmp: str | None = None
    part_path: str | None = None
    try:
        target = await _resolve_delta_target(bucket, path)
        delta = _parse_delta_request(metadata)
        instructions = delta.instructions
        file_location = target.file_location

        # The rebuild materialises `new_size` bytes on disk: enforce the same
        # size cap and free-space reserve as a full upload. Without this, N copy
        # ops (all <= base_size) can declare an arbitrarily large new_size and
        # amplify a small request into a disk-exhausting write.
        enforce_size_cap(instructions.new_size, get_max_upload_size(), label="Delta result")
        ensure_disk_space(instructions.new_size)
        # Early refusal before the rebuild; the charge is settled after the
        # arbitration, which decides how many versions stay on disk.
        await asyncio.to_thread(
            enforce_storage_quota, bucket, instructions.new_size - existing_size(file_location)
        )

        # The per-file lock serializes concurrent applies on one file (they would
        # otherwise share the .delta.part sibling).
        async with get_file_lock_manager().acquire(file_location):
            early = await _check_base(file_location, instructions, path=path, start_time=start_time)
            if early is not None:
                return early

            literal_tmp, literal_size = await _park_literal_payload(
                file, file_location, compressed=delta.compressed
            )
            # The resident literal is now reflected in the free-space reading:
            # re-run the reserve check before the rebuild allocates another
            # ``new_size`` beside it (the preflight ran before the staging existed).
            ensure_disk_space(instructions.new_size)

            invalid = validate_op_bounds(
                instructions.ops,
                base_size=Path(file_location).stat().st_size,
                literal_size=literal_size,
                new_size=instructions.new_size,
            )
            if invalid is not None:
                return _unprocessable(invalid)

            part_path = transfer_sidecar(file_location, PARTIAL_DELTA_SUFFIX)
            rebuild_start = time.time()
            try:
                rebuilt_sha256 = await asyncio.to_thread(
                    _rebuild_from_literal,
                    file_location,
                    instructions.ops,
                    literal_tmp,
                    part_path,
                    instructions.new_sha256,
                    instructions.new_size,
                )
            except ReconstructionMismatch as mismatch:
                details = dict(mismatch.details)
                reason = str(details.pop("reason", MISMATCH_HASH))
                return _unprocessable(reason, **details)
            rebuild_duration = time.time() - rebuild_start

            delta_result = _arbitrate_delta(bucket, target, delta, rebuilt_sha256)
            rejection = plan_conflict_rejection(
                delta_result,
                kind="Delta upload",
                final_path=file_location,
                sha_prefix=rebuilt_sha256[:12],
            )
            growth = arbitrated_growth(
                rejection,
                instructions.new_size,
                file_location,
                keeps_previous=delta_result.outcome is ArbitrationOutcome.accepted_conflict_won
                and Path(file_location).exists(),
            )
            await asyncio.to_thread(enforce_storage_quota, bucket, growth)
            if rejection is not None and rejection.conflicted_path is not None:
                record_growth(bucket, growth)
            _raise_on_delta_conflict(rejection, part_path)
            published = await _publish_delta(
                bucket=bucket,
                path=path,
                target=target,
                request=delta,
                delta_result=delta_result,
                part_path=part_path,
                rebuilt_sha256=rebuilt_sha256,
                literal_size=literal_size,
                rebuild_duration=rebuild_duration,
                start_time=start_time,
            )
            if published.status_code < 300:  # not the destination-changed 409
                record_growth(bucket, growth)
            return published
    except (
        InvalidBucketNameError,
        InvalidPathError,
        HSyncFileNotFoundError,
        SupersededError,
        ConflictLostError,
        InsufficientStorageError,
        StorageQuotaExceededError,
        ValidationError,
    ):
        _record_delta_upload(start_time, "failure")
        raise
    except DeltaError as exc:
        _record_delta_upload(start_time, "failure")
        return _unprocessable("delta_apply_failed", error=exc.message)
    except Exception as exc:
        _record_delta_upload(start_time, "failure")
        log.error(f"Delta apply failed for {path}: {exc}", exc_info=True)
        raise UploadError(
            message="Delta apply failed",
            details={"path": path, "error": type(exc).__name__},
        ) from exc
    finally:
        for leftover in (literal_tmp, part_path):
            if leftover and Path(leftover).exists():
                try:
                    Path(leftover).unlink()
                except OSError:
                    log.warning(f"Cannot remove delta leftover: {leftover}")

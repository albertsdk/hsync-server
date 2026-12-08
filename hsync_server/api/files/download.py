# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
File download endpoint for HSYNC Server.

This module provides the REST API endpoint for file download with:
- Streaming response
- Optional zstd compression
- Range request support (for resumable downloads)
"""

import asyncio
import hashlib
import os
import stat as stat_module
from collections.abc import AsyncIterator
from time import monotonic
from typing import Annotated, BinaryIO

from fastapi import BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from hsync_common.constants import HEADER_CHECKSUM_SHA256, HEADER_UNCOMPRESSED_SIZE
from hsync_common.format import format_bytes, format_duration
from hsync_common.hashing import adaptive_chunk_size
from hsync_common.http_range import parse_range_header
from hsync_common.path_validation import open_within
from hsync_common.protocol.rest import REST_FILES_DOWNLOAD_SUFFIX, rest_bucket_template
from hsync_common.transfer_paths import transfer_sidecar
from loguru import logger as log

from hsync_server.api.authz import check_bucket_access
from hsync_server.api.utils import build_content_disposition, resolve_within_bucket
from hsync_server.auth import AuthContext, verify_api_key
from hsync_server.compression import (
    CONTENT_ENCODING_ZSTD,
    async_compress_stream,
    should_compress,
)
from hsync_server.config import (
    get_buckets_path,
    get_compression_enabled,
    get_max_concurrent_downloads,
)
from hsync_server.constants import BACKUP_SUFFIX, CONTENT_TYPE_OCTET_STREAM, ActionLabel
from hsync_server.exceptions import FileNotFoundError as HSyncFileNotFoundError
from hsync_server.exceptions import InvalidPathError
from hsync_server.hashes import get_sha256_hash_for_stat, set_sha256_hash_for_stat
from hsync_server.rate_limiter import RATE_LIMIT_DOWNLOAD, limiter
from hsync_server.routers import auth_router

# Body read size for identity serves: large enough to keep syscall overhead out
# of a multi-GB transfer, small enough to bound the memory a slow reader pins.
_BODY_CHUNK_BYTES = 256 * 1024

# Concurrent download streams. Each one pins a descriptor and a reader for as
# long as the client keeps reading, so an unbounded set of slow readers can
# exhaust the process's file descriptors even though the start rate is limited.
_ACTIVE_DOWNLOADS = 0


def _acquire_download_slot() -> bool:
    """Reserve one of the ``HSYNC_MAX_CONCURRENT_DOWNLOADS`` slots."""
    global _ACTIVE_DOWNLOADS
    limit = get_max_concurrent_downloads()
    if limit > 0 and limit <= _ACTIVE_DOWNLOADS:
        return False
    _ACTIVE_DOWNLOADS += 1
    return True


def _release_download_slot() -> None:
    """Return a download slot once its body is finished or aborted."""
    global _ACTIVE_DOWNLOADS
    _ACTIVE_DOWNLOADS = max(_ACTIVE_DOWNLOADS - 1, 0)


async def _stream_with_slot(iterator: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Yield *iterator*, releasing the download slot when the body ends."""
    try:
        async for chunk in iterator:
            yield chunk
    finally:
        _release_download_slot()


def _too_many_downloads() -> JSONResponse:
    """Answer 503 when the concurrent-download budget is exhausted."""
    return JSONResponse(
        status_code=503,
        content={"error": "HSYNC-1008", "message": "Too many downloads in flight"},
        headers={"Retry-After": "1"},
    )


@auth_router.get(rest_bucket_template(REST_FILES_DOWNLOAD_SUFFIX))
@limiter.limit(RATE_LIMIT_DOWNLOAD)
async def download_file(
    request: Request,  # Required by rate limiter
    background_tasks: BackgroundTasks,
    bucket: str,
    ctx: Annotated[AuthContext, Depends(verify_api_key)],
    filename: str,
    cid: str = "",
):
    """
    Download a file from a bucket with optional zstd compression.

    Streams the file content as a response with appropriate headers.
    If compression is enabled and beneficial, compresses the file before sending.

    Args:
        request: The incoming FastAPI request.
        bucket: Name of the bucket containing the file.
        filename: Path to the file within the bucket.

    Returns:
        StreamingResponse with the file content for download.

    Raises:
        InvalidBucketNameError: If bucket name is invalid.
        InvalidPathError: If path is invalid.
        HSyncFileNotFoundError: If file does not exist.
    """
    check_bucket_access(bucket, ctx)
    t0 = monotonic()
    # Confine to *this* bucket: the filename is untrusted input and must
    # never escape into a sibling bucket or outside the storage root. The
    # full resolve is intentional here: a symlink whose target stays inside
    # the bucket is served transparently (the standard static-server
    # semantics), while one whose target escapes the bucket never resolves
    # within the confinement and is rejected as InvalidPathError. Symlinks
    # are *replicated* structurally via the WS symlink event and the
    # /symlinks endpoint; this endpoint only serves content on demand.
    file = resolve_within_bucket(bucket, filename)
    if file is None:
        raise InvalidPathError(details={"path": filename})

    # The primary file is always complete: every writer publishes through an
    # atomic same-directory ``replace``, so a concurrent overwrite is observed
    # as either the old or the new inode, never a partial one — serving it
    # already returns the complete previous version while an upload is in
    # flight. The transient ``<path>.backup`` snapshot (created at the start of
    # an overwrite, removed once its publish completes) is thus only a fallback
    # for the rare case where the primary itself is absent. Preferring the
    # backup was a TOCTOU: the uploader could remove it between the existence
    # check and the stat / checksum / response, turning a benign concurrent
    # overwrite into a 500.
    backup_file = transfer_sidecar(file, BACKUP_SUFFIX)

    # One descriptor serves the whole request: the digest is computed from it and
    # the body is bounded to the length taken with it, so the checksum header and
    # the streamed bytes always describe the same version (ADR-0063). The open is
    # descriptor-relative and walks the parents with O_NOFOLLOW, so a parent
    # swapped for a symlink after the path validation cannot redirect the read.
    # A file removed or replaced between the resolution and the open maps to the
    # same 404 a stat would have produced rather than an unhandled 500.
    try:
        stream, st = await asyncio.to_thread(_open_serving_file, bucket, filename)
    except OSError:
        # The transient ``<path>.backup`` sidecar is service-owned: its name is
        # derived from the already-validated path (and may be a compacted alias
        # for a 255-byte name), so it is opened by path rather than through the
        # wire-path walk.
        try:
            stream, st = await asyncio.to_thread(_open_serving_path, backup_file)
        except OSError:
            raise HSyncFileNotFoundError(details={"bucket": bucket, "filename": filename})
        file = backup_file
    if not stat_module.S_ISREG(st.st_mode):
        stream.close()
        raise HSyncFileNotFoundError(details={"bucket": bucket, "filename": filename})
    file_size = st.st_size

    # The cached digest is only usable when it describes *this* descriptor (the
    # path may already hold another version); a miss hashes the descriptor and
    # caches the result under the same identity.
    try:
        sha256sum = get_sha256_hash_for_stat(file, st)
        if sha256sum is None:
            sha256sum = await asyncio.to_thread(_digest_of_descriptor, stream, file_size)
            set_sha256_hash_for_stat(file, sha256sum, st)
    except OSError:
        stream.close()
        raise HSyncFileNotFoundError(details={"bucket": bucket, "filename": filename})

    checksum_header = {HEADER_CHECKSUM_SHA256: sha256sum} if sha256sum else {}

    range_header = request.headers.get("range")
    byte_range = parse_range_header(range_header, file_size)
    if range_header is not None and byte_range is None:
        # Unsatisfiable (or a range we do not speak): the client restarts.
        stream.close()
        return Response(
            status_code=416,
            headers={"Content-Range": f"bytes */{file_size}", "Accept-Ranges": "bytes"},
        )

    # - Compression is enabled on server
    # - File is compressible (not too small, not pre-compressed)
    # - No Range request (a resume needs exact byte offsets)
    use_compression = (
        byte_range is None and get_compression_enabled() and should_compress(filename, file_size)
    )

    # The download log is deferred to a background task so it can include the
    # actual transfer duration: the response body is streamed after this
    # function returns, so the wall-clock time is only known once the last
    # byte has been sent to the client.
    cid_suffix = f" (CID: {cid})" if cid else ""
    zstd_suffix = ", zstd" if use_compression else ""

    def _log_download_duration() -> None:
        log.info(
            f'{ActionLabel.DOWNLOAD} "{bucket}/{filename}"{cid_suffix} '
            f"{format_bytes(file_size)}{zstd_suffix} "
            f"{format_duration(monotonic() - t0, subsecond=True)}"
        )

    background_tasks.add_task(_log_download_duration)

    # Take a download slot only now: the descriptor is open and the response is
    # about to stream, so the budget covers the sockets that actually pin a
    # reader for their whole duration.
    if not _acquire_download_slot():
        stream.close()
        return _too_many_downloads()

    if use_compression:
        # Streaming compression over the *served descriptor*, so the frame
        # carries the version whose digest is advertised. Nothing is buffered:
        # the file and its compressed form stay on the wire chunk by chunk.
        log.debug(f"Compressed streaming download: {file} ({file_size} bytes)")
        return StreamingResponse(
            _stream_with_slot(async_compress_stream(file, stream=stream, size=file_size)),
            media_type=CONTENT_TYPE_OCTET_STREAM,
            headers={
                "Content-Encoding": CONTENT_ENCODING_ZSTD,
                "Content-Disposition": build_content_disposition(
                    filename.rsplit("/", maxsplit=1)[-1]
                ),
                # The compressed body is chunked (no Content-Length); this lets a
                # client that does not read the listing still know the final size
                # for progress/pre-allocation. A resumed transfer uses identity.
                HEADER_UNCOMPRESSED_SIZE: str(file_size),
                **checksum_header,
            },
        )

    if byte_range is not None:
        start, end = byte_range
        return StreamingResponse(
            _stream_with_slot(_iter_descriptor(stream, start, end)),
            status_code=206,
            media_type=CONTENT_TYPE_OCTET_STREAM,
            headers={
                "Content-Range": f"bytes {start}-{end - 1}/{file_size}",
                "Content-Length": str(end - start),
                "Accept-Ranges": "bytes",
                **checksum_header,
            },
        )

    return StreamingResponse(
        _stream_with_slot(_iter_descriptor(stream, 0, file_size)),
        media_type=CONTENT_TYPE_OCTET_STREAM,
        headers={
            "Content-Length": str(file_size),
            "Accept-Ranges": "bytes",
            **checksum_header,
        },
    )


def _open_serving_file(bucket: str, rel: str) -> tuple[BinaryIO, os.stat_result]:
    """Open *rel* inside *bucket* and describe it from the same descriptor.

    The walk is descriptor-relative and refuses a symlink at any intermediate
    directory (``hsync_common.path_validation.open_within``), so a parent
    swapped for a link between the path validation and the open cannot redirect
    the read into another bucket. A link at the endpoint is served through its
    target — the standard static-server semantics the sync model replicates the
    link with ``is_safe_symlink_target``, so it cannot escape the bucket. The
    descriptor — not the path — is the source of truth for the response: its
    ``fstat`` gives the length the body is bounded to, and the digest is
    computed from it, so a concurrent replace cannot make the two disagree.
    """
    base = get_buckets_path() + "/" + bucket
    try:
        fd = open_within(base, rel, os.O_RDONLY, resolve_final=False)
    except PermissionError:
        # Endpoint is a link: follow it (the parents were already validated).
        fd = open_within(base, rel, os.O_RDONLY)
    stream = os.fdopen(fd, "rb")
    try:
        return stream, os.fstat(stream.fileno())
    except OSError:
        stream.close()
        raise


def _open_serving_path(path: str) -> tuple[BinaryIO, os.stat_result]:
    """Open a service-owned path and describe it from the descriptor.

    Used only for the ``.backup`` sidecar, whose name the server derives itself
    (the client-supplied endpoint goes through :func:`_open_serving_file`).
    """
    stream = open(path, "rb")
    try:
        return stream, os.fstat(stream.fileno())
    except OSError:
        stream.close()
        raise


def _digest_of_descriptor(stream: BinaryIO, length: int) -> str:
    """SHA-256 of the first *length* bytes of *stream*, leaving it rewound.

    Reading exactly the ``fstat`` length keeps the digest and the served body in
    agreement even if a writer appends to the file in place while it is hashed.
    """
    digest = hashlib.sha256()
    chunk_size = adaptive_chunk_size(length)
    remaining = length
    while remaining > 0:
        chunk = stream.read(min(remaining, chunk_size))
        if not chunk:
            break
        digest.update(chunk)
        remaining -= len(chunk)
    stream.seek(0)
    return digest.hexdigest()


async def _iter_descriptor(stream: BinaryIO, start: int, end: int) -> AsyncIterator[bytes]:
    """Stream ``[start, end)`` from *stream*, which is closed at the end.

    A file truncated under the response ends the body early; the client sees a
    short wire body and retries, the same contract the previous implementation
    had.
    """
    try:
        await asyncio.to_thread(stream.seek, start)
        remaining = end - start
        while remaining > 0:
            chunk = await asyncio.to_thread(stream.read, min(remaining, _BODY_CHUNK_BYTES))
            if not chunk:
                return
            remaining -= len(chunk)
            yield chunk
    finally:
        stream.close()

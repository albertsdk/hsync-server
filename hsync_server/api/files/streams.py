# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Early-transfer sessions: receive a file while it is still written (ADR-0070),
and let other devices copy it before the commit (ADR-0071).

The registry (``hsync_server.stream_sessions``) owns addressing, lease and
staging. This module adds what depends on the server: bucket access, the storage
limits, checked again on every write because the final size is unknown, and the
publish of a commit, which is the one of an ordinary upload.
"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from typing import Annotated

from fastapi import Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from hsync_common.constants import CONTENT_TYPE_OCTET_STREAM
from hsync_common.hashing import compute_block_digests
from hsync_common.models.sentinel import nearest_existing_dir, prune_empty_ancestors
from hsync_common.models.version import decode_wire_vclock
from hsync_common.protocol.rest import (
    REST_FILES_STREAM_BLOCKS_SUFFIX,
    REST_FILES_STREAM_COMMIT_SUFFIX,
    REST_FILES_STREAM_READ_BLOCKS_SUFFIX,
    REST_FILES_STREAM_READ_MANIFEST_SUFFIX,
    REST_FILES_STREAM_SUFFIX,
    REST_FILES_STREAMS_SUFFIX,
    rest_bucket_template,
)
from hsync_common.protocol.stream_reads import StreamManifest
from hsync_common.protocol.stream_sessions import (
    STREAM_BLOCK_SIZE,
    STREAM_LEASE_S,
    StreamCommitRequest,
    StreamOpenRequest,
    StreamOpenResponse,
    StreamProgressResponse,
)
from hsync_common.stream_reads import (
    StreamReadLimitError,
    StreamReadNotFoundError,
    StreamReadOpenError,
)
from hsync_common.stream_store import (
    StreamBusyError,
    StreamLimitError,
    StreamNotFoundError,
    StreamWriteError,
    seal_staging,
)
from starlette.types import Receive, Scope, Send

from hsync_server.api.authz import (
    bucket_path,
    check_bucket_access,
    check_session_cid,
    ensure_bucket_access,
)
from hsync_server.api.limits import enforce_size_cap, ensure_disk_space
from hsync_server.api.paths import require_within_bucket
from hsync_server.auth import AuthContext, verify_api_key
from hsync_server.config import get_max_upload_size
from hsync_server.exceptions import (
    ConflictError,
    EarlyReadLimitError,
    ResourceNotFoundError,
    TransferSessionBusyError,
    TransferSessionLimitError,
    ValidationError,
)
from hsync_server.rate_limiter import RATE_LIMIT_STREAM, limiter
from hsync_server.routers import auth_router
from hsync_server.storage_quota import enforce_storage_quota
from hsync_server.stream_sessions import session_frames_sent, stream_reads, stream_sessions
from hsync_server.tombstones import deletion_marker_snapshot

from .upload import (
    arbitrate_publish_upload,
    broadcast_and_respond,
    reject_covered_by_tree_delete,
    require_checksum,
    require_storable_filename,
)

Account = Annotated[AuthContext, Depends(verify_api_key)]


@contextmanager
def _session_errors() -> Iterator[None]:
    """Answer the registry's refusals with the server's error envelope."""
    try:
        yield
    except StreamNotFoundError as exc:
        raise ResourceNotFoundError(message=str(exc)) from exc
    except StreamWriteError as exc:
        raise ValidationError(message=str(exc)) from exc
    except StreamBusyError as exc:
        raise TransferSessionBusyError from exc
    except StreamLimitError as exc:
        raise TransferSessionLimitError(retry_after_s=30) from exc


def _destination(bucket: str, relpath: str) -> tuple[str, str, str]:
    """Validate *relpath*; return ``(directory, filename, absolute path)``."""
    directory, _, filename = relpath.rpartition("/")
    require_storable_filename(filename)
    location = f"{require_within_bucket(bucket, directory)}/{filename}"
    reject_covered_by_tree_delete(location, directory, filename)
    return directory, filename, location


def _digest_staging(staging: str) -> tuple[str, list[bytes]]:
    with open(staging, "rb") as stream:
        return compute_block_digests(stream, STREAM_BLOCK_SIZE)


@auth_router.post(
    rest_bucket_template(REST_FILES_STREAMS_SUFFIX),
    status_code=201,
    response_model=StreamOpenResponse,
)
@limiter.limit(RATE_LIMIT_STREAM)
async def open_stream(
    request: Request,  # Required by rate limiter, like the response
    response: Response,
    bucket: str,
    body: StreamOpenRequest,
    cid: str,
    ctx: Account,
) -> StreamOpenResponse:
    """Open a session for a new file; 409 when the path already exists."""
    ensure_bucket_access(bucket, ctx)
    check_session_cid(bucket, cid, ctx)
    _, _, location = _destination(bucket, body.path)
    path = Path(location)
    if path.is_symlink() or path.exists():
        raise ConflictError(message="File already present", details={"path": body.path})
    ensure_disk_space(STREAM_BLOCK_SIZE)
    root = str(bucket_path(bucket))
    with _session_errors():
        session = await asyncio.to_thread(
            stream_sessions().open,
            owner=ctx.id,
            bucket=bucket,
            path=body.path,
            directory=root,
            cid=cid,
            context=deletion_marker_snapshot(bucket, root, location),
        )
    return StreamOpenResponse(
        stream_id=session.stream_id, block_size=STREAM_BLOCK_SIZE, lease_s=STREAM_LEASE_S
    )


@auth_router.put(
    rest_bucket_template(REST_FILES_STREAM_BLOCKS_SUFFIX), response_model=StreamProgressResponse
)
@limiter.limit(RATE_LIMIT_STREAM)
async def write_stream_blocks(
    request: Request,
    response: Response,
    bucket: str,
    stream_id: str,
    cid: str,
    ctx: Account,
    offset: Annotated[int, Query(ge=0)],
    size: Annotated[int, Query(gt=0)],
    compressed: bool = False,
) -> StreamProgressResponse:
    """Store consecutive blocks; the body is raw or one zstd frame of *size* bytes."""
    check_bucket_access(bucket, ctx)
    check_session_cid(bucket, cid, ctx)
    store = stream_sessions()
    with _session_errors():
        session = store.get(stream_id, owner=ctx.id, bucket=bucket)
        end = offset + size
        enforce_size_cap(end, get_max_upload_size())
        growth = max(0, end - session.size)
        ensure_disk_space(growth)
        await asyncio.to_thread(enforce_storage_quota, bucket, growth)
        with store.writing(session, offset=offset, length=size, compressed=compressed) as writer:
            async for chunk in request.stream():
                if chunk:
                    await asyncio.to_thread(writer.feed, chunk)
    return StreamProgressResponse(received=session.received)


@auth_router.get(
    rest_bucket_template(REST_FILES_STREAM_SUFFIX), response_model=StreamProgressResponse
)
@limiter.limit(RATE_LIMIT_STREAM)
async def get_stream(
    request: Request, response: Response, bucket: str, stream_id: str, cid: str, ctx: Account
) -> StreamProgressResponse:
    """Report the received length and renew the lease."""
    check_bucket_access(bucket, ctx)
    check_session_cid(bucket, cid, ctx)
    with _session_errors():
        session = stream_sessions().get(stream_id, owner=ctx.id, bucket=bucket)
    return StreamProgressResponse(received=session.received)


@auth_router.delete(rest_bucket_template(REST_FILES_STREAM_SUFFIX))
@limiter.limit(RATE_LIMIT_STREAM)
async def discard_stream(
    request: Request, bucket: str, stream_id: str, cid: str, ctx: Account
) -> JSONResponse:
    """Drop the session and everything it staged."""
    check_bucket_access(bucket, ctx)
    check_session_cid(bucket, cid, ctx)
    with _session_errors():
        await asyncio.to_thread(
            stream_sessions().discard,
            stream_id,
            owner=ctx.id,
            bucket=bucket,
            reason="discarded by the sender",
        )
    return JSONResponse(content={"info": "Transfer session discarded"})


@auth_router.post(rest_bucket_template(REST_FILES_STREAM_COMMIT_SUFFIX), status_code=201)
@limiter.limit(RATE_LIMIT_STREAM)
async def commit_stream(
    request: Request,
    bucket: str,
    stream_id: str,
    body: StreamCommitRequest,
    cid: str,
    ctx: Account,
) -> JSONResponse:
    """Verify the staged file and publish it like an upload.

    A refused commit ends the session: the sender repeats the file as an ordinary
    upload, which is the only path that replaces a file or resolves a conflict.
    """
    check_bucket_access(bucket, ctx)
    check_session_cid(bucket, cid, ctx)
    t0 = monotonic()
    with _session_errors():
        session = stream_sessions().take(stream_id, owner=ctx.id, bucket=bucket)
        root = str(bucket_path(bucket))
        parent = keep_dir = Path(root)
        published = False
        try:
            with stream_reads().kept_alive(session.read_id):
                directory, filename, location = _destination(bucket, body.path)
                parent = Path(location).parent
                keep_dir = nearest_existing_dir(parent, root=root)
                enforce_size_cap(body.size, get_max_upload_size())
                await asyncio.to_thread(seal_staging, session, body.size)
                actual, blocks = await asyncio.to_thread(_digest_staging, session.staging)
                digest = require_checksum(body.sha256sum, actual)
                src, resolution, result, refusal = await arbitrate_publish_upload(
                    bucket=bucket,
                    path=directory,
                    filename=filename,
                    cid=cid,
                    mtime=str(body.mtime) if body.mtime else "",
                    permissions=body.permissions,
                    version_id=body.version_id,
                    corrected_mtime=body.corrected_mtime,
                    incoming_vclock_raw=decode_wire_vclock(body.vclock),
                    local_bucket=root,
                    file_location=location,
                    file_location_tmp=session.staging,
                    backup_path=None,
                    sha256sum_tmp=digest,
                    received_bytes=body.size,
                    bucket_root=root,
                    dest_existed=False,
                    # The snapshot describes the path the session was opened for.
                    dest_marker=(
                        session.context
                        if body.path == session.path
                        else deletion_marker_snapshot(bucket, root, location)
                    ),
                    create_only=True,
                )
                if refusal is not None:
                    return refusal
                published = True
                stream_reads().commit(
                    session.read_id, path=body.path, size=body.size, sha256sum=digest, blocks=blocks
                )
                await session_frames_sent(bucket)
        finally:
            stream_reads().discard(session.read_id)  # without effect once committed
            await asyncio.to_thread(Path(session.staging).unlink, missing_ok=True)
            if not published:
                # A rename that failed after its parents were created must not
                # leave (and so propagate) directories without the file.
                prune_empty_ancestors(parent, keep_root=keep_dir)
    assert result is not None  # a published commit always has an arbitration result
    return await broadcast_and_respond(
        src=src,
        cid=cid,
        local_bucket=root,
        bucket=bucket,
        total_bytes=body.size,
        t0=t0,
        resolution=resolution,
        result=result,
        path=directory,
        filename=filename,
    )


class _BlockResponse(Response):
    """A block body that keeps its read slot until it is sent or the peer leaves."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            stream_reads().release_slot()


@auth_router.get(
    rest_bucket_template(REST_FILES_STREAM_READ_BLOCKS_SUFFIX),
    response_class=Response,
    responses={204: {"description": "No further whole block is available yet"}},
)
@limiter.limit(RATE_LIMIT_STREAM)
async def read_stream_blocks(
    request: Request,
    bucket: str,
    read_id: str,
    ctx: Account,
    offset: Annotated[int, Query(ge=0)],
) -> Response:
    """Return the available whole blocks from *offset*, up to a bounded size."""
    check_bucket_access(bucket, ctx)
    reads = stream_reads()
    try:
        reads.acquire_slot()
    except StreamReadLimitError as exc:
        raise EarlyReadLimitError(retry_after_s=1) from exc
    data = b""
    try:
        data = await asyncio.to_thread(reads.read_blocks, read_id, bucket=bucket, offset=offset)
    except StreamReadNotFoundError as exc:
        raise ResourceNotFoundError(message=str(exc)) from exc
    except ValueError as exc:
        raise ValidationError(message=str(exc)) from exc
    finally:
        if not data:
            reads.release_slot()
    if not data:
        return Response(status_code=204)
    return _BlockResponse(data, media_type=CONTENT_TYPE_OCTET_STREAM)


@auth_router.get(
    rest_bucket_template(REST_FILES_STREAM_READ_MANIFEST_SUFFIX), response_model=StreamManifest
)
@limiter.limit(RATE_LIMIT_STREAM)
async def read_stream_manifest(
    request: Request, response: Response, bucket: str, read_id: str, ctx: Account
) -> StreamManifest:
    """Describe the committed file block by block; 409 while the session is open."""
    check_bucket_access(bucket, ctx)
    try:
        return stream_reads().manifest(read_id, bucket=bucket)
    except StreamReadNotFoundError as exc:
        raise ResourceNotFoundError(message=str(exc)) from exc
    except StreamReadOpenError as exc:
        raise ConflictError(message=str(exc)) from exc

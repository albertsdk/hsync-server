# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Receive a large upload straight into the bucket's staging area.

FastAPI receives a whole form before it calls the endpoint, into a spool file
that a lost connection deletes. This route swaps that spool for a staging file in
the bucket root as soon as the fields before the file part describe it, so that:

- a lost connection leaves a ``.hsync-part`` file the sender resumes from (ADR-0011);
- the complete file is renamed into place instead of being written twice;
- other devices can read a new file while it arrives (ADR-0071).

The endpoint then receives a :class:`StagedUpload`, which already holds the bytes
of an earlier attempt. Smaller and compressed uploads keep the ordinary spool.

Consumer: ``hsync_server.api.files.upload``.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import ExitStack, aclosing
from pathlib import Path
from time import monotonic
from typing import Any, cast

from fastapi import HTTPException, Request, Response, UploadFile
from fastapi.routing import APIRoute
from hsync_common.constants import PARTIAL_DOWNLOAD_SUFFIX
from hsync_common.deletions import covered_by_tree_delete
from hsync_common.hashing import BlockDigester
from hsync_common.protocol.stream_sessions import STREAM_BLOCK_SIZE
from hsync_common.stream_store import new_staging_path
from hsync_common.transfer_paths import transfer_sidecar
from loguru import logger as log
from slowapi.errors import RateLimitExceeded
from starlette.datastructures import FormData, Headers
from starlette.formparsers import MultiPartException, MultiPartParser

from hsync_server.api.authz import check_bucket_access, check_session_cid
from hsync_server.api.limits import enforce_size_cap, ensure_disk_space
from hsync_server.api.paths import require_within_bucket
from hsync_server.auth import admin_network_allowed, bearer_credentials, verify_token
from hsync_server.auth_store import get_auth_store
from hsync_server.config import get_max_upload_size
from hsync_server.exceptions import ForbiddenError, HSyncError
from hsync_server.middleware import _RequestBodyTooLarge
from hsync_server.rate_limiter import get_request_address
from hsync_server.storage_quota import enforce_storage_quota, existing_size, record_growth
from hsync_server.stream_sessions import session_frames_sent, stream_reads

__all__ = ["StagedUpload", "StagedUploadRoute", "release_stalled_upload"]

# Below this size the ordinary spool never leaves the memory.
STAGED_MIN_SIZE = MultiPartParser.spool_max_size
_READ_CHUNK = 1024 * 1024
# A sender that tries again has given up on a connection this silent.
_STALLED_S = 5.0
_receiving: dict[str, StagedUpload] = {}


def release_stalled_upload(location: str) -> None:
    """Make the bytes of a silent earlier connection for *location* resumable.

    A network that disappears closes nothing: the server notices it minutes later,
    long after the sender is back.

    Consumers: the upload route and ``upload-status``.
    """
    staged = _receiving.get(transfer_sidecar(location, PARTIAL_DOWNLOAD_SUFFIX))
    if staged is not None and staged.idle_s >= _STALLED_S:
        staged.keep_for_resume()


def _staging_directory(bucket: str, location: str) -> str:
    """The bucket root, or a directory on the file system *location* is on.

    Startup removes leftovers from the bucket root only, but a file can only be
    renamed within one file system, and a bucket may contain mounted ones.
    """
    root = require_within_bucket(bucket, "")
    parent = Path(location).parent
    while not parent.exists():
        parent = parent.parent
    return root if _device(parent) == _device(root) else str(parent)


def _device(path: str | Path) -> int:
    return os.stat(path).st_dev


def _create_private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


class StagedUpload(UploadFile):
    """A file part received into a staging file of its bucket."""

    def __init__(
        self,
        original: UploadFile,
        *,
        bucket: str,
        path: str,
        location: str,
        staging: str,
        offset: int,
        expected: int,
    ) -> None:
        """Replace *original*, which has received nothing yet.

        Args:
            original: The part as the parser created it.
            bucket: Bucket name.
            path: Bucket-relative path of the file.
            location: Absolute path of the file.
            staging: The staging file; it holds the first *offset* bytes.
            offset: Bytes received by earlier attempts.
            expected: Declared size of the complete file.
        """
        stream = open(staging, "ab", opener=_create_private)
        super().__init__(
            cast(Any, stream), size=offset, filename=original.filename, headers=original.headers
        )
        self.staging = staging
        self.read_id: str | None = None
        self._bucket = bucket
        self._path = path
        self._location = location
        self._expected = expected
        self.digest = hashlib.sha256()
        self._digester = BlockDigester(STREAM_BLOCK_SIZE)
        # The bytes of an earlier attempt are hashed with the rest at the end:
        # reading them now would keep the sender waiting past its timeout.
        self._hashed = offset == 0
        self._offset = offset
        self._last_write = monotonic()
        self._partial = transfer_sidecar(location, PARTIAL_DOWNLOAD_SUFFIX)
        self._ending = threading.Lock()
        self._ended = False
        _receiving[self._partial] = self

    @property
    def idle_s(self) -> float:
        """Seconds since the last bytes arrived."""
        return monotonic() - self._last_write

    async def write(self, data: bytes) -> None:
        """Store the next bytes and tell the readers."""
        if self._ended:
            raise ConnectionError("The upload continues on another connection")
        self._last_write = monotonic()
        await super().write(data)
        if self._hashed:
            self._update(data)
        if self.read_id is not None:
            received = self.size or 0
            stream_reads().advance(self.read_id, received - received % STREAM_BLOCK_SIZE)

    async def complete(self) -> int:
        """Flush the staging file to disk and return its size; ``digest`` is final then."""
        self._end()
        await asyncio.to_thread(self._complete)
        return self.size or 0

    async def publish(self, sha256sum: str) -> None:
        """Announce the committed file; its ordinary event may follow at once."""
        if self.read_id is None:
            return
        stream_reads().commit(
            self.read_id,
            path=self._path,
            size=self.size or 0,
            sha256sum=sha256sum.lower(),
            blocks=self._digester.digests(),
        )
        await session_frames_sent(self._bucket)

    def keep_for_resume(self, *, received: bool = True) -> None:
        """Leave the bytes as the ``.hsync-part`` file the sender resumes from.

        Args:
            received: Keep what this request received too, not only the bytes of
                the earlier attempts.
        """
        if not self._end():
            return
        self.file.close()
        try:
            size = min(self.size or 0, os.path.getsize(self.staging))
            if size > self._expected:
                size = self._offset
            if not received or not self._may_grow():
                size = min(size, self._offset)
            if size == self._expected:
                # The status probe discards a file with nothing left to send.
                size -= 1
            if (
                size <= 0
                or covered_by_tree_delete(self._location)
                or (os.path.exists(self._partial) and os.path.getsize(self._partial) >= size)
            ):
                return
            Path(self._partial).parent.mkdir(parents=True, exist_ok=True)
            os.truncate(self.staging, size)
            os.replace(self.staging, self._partial)
            record_growth(self._bucket, size - self._offset)
        except OSError as exc:
            log.debug(f'Interrupted upload of "{self._bucket}/{self._path}" not kept: {exc}')
            return
        log.info(
            f'Upload of "{self._bucket}/{self._path}" interrupted: '
            f"{size} of {self._expected} bytes kept"
        )

    def remove(self) -> None:
        """Delete the staging file if it was neither published nor kept."""
        self._end()
        self.file.close()
        Path(self.staging).unlink(missing_ok=True)

    def _end(self) -> bool:
        """Stop receiving; ``False`` when that had already happened."""
        with self._ending:
            ended, self._ended = self._ended, True
        if _receiving.get(self._partial) is self:
            del _receiving[self._partial]
        return not ended

    def _may_grow(self) -> bool:
        try:
            enforce_storage_quota(
                self._bucket,
                self._expected - existing_size(self._location),
                destination=self._location,
            )
        except HSyncError:
            return False
        return True

    def _update(self, data: bytes) -> None:
        self.digest.update(data)
        if self.read_id is not None:
            self._digester.update(data)

    def _complete(self) -> None:
        self.file.flush()
        os.fsync(self.file.fileno())
        self.file.close()
        if self._hashed:
            return
        with open(self.staging, "rb") as stream:
            while chunk := stream.read(_READ_CHUNK):
                self._update(chunk)
        self._hashed = True


class _Parser(MultiPartParser):
    def __init__(
        self,
        headers: Headers,
        stream: AsyncGenerator[bytes],
        *,
        stage: Callable[[dict[str, Any], UploadFile], StagedUpload | None],
        **limits: Any,
    ) -> None:
        super().__init__(headers, stream, **limits)
        self._stage = stage

    def on_headers_finished(self) -> None:
        super().on_headers_finished()
        part = self._current_part
        if part.file is None or part.field_name != "file":
            return
        staged = self._stage(dict(self.items), cast(UploadFile, part.file))
        if staged is not None:
            part.file.file.close()
            part.file = staged
            self._files_to_close_on_error.append(cast(Any, staged.file))


class _StagingRequest(Request):
    """A request whose form receives its file part into the bucket."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.cleanup = ExitStack()
        self.staged: StagedUpload | None = None
        self._received = False

    async def form(self, **limits: Any) -> FormData:  # type: ignore[override]
        """Parse the multipart body (the only form this route accepts)."""
        if not self.headers.get("Content-Type", "").lower().startswith("multipart/form-data"):
            return await super().form(**limits)
        try:
            async with aclosing(self.stream()) as stream:
                form = await _Parser(self.headers, stream, stage=self._stage, **limits).parse()
        except MultiPartException as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        except _RequestBodyTooLarge:
            raise
        except BaseException:
            # The sender left, or stalled until the middleware gave up on it.
            await self.keep_for_resume()
            raise
        self._received = True
        if self.staged is not None:
            # Checking and publishing a very large file outlasts the lease.
            self.cleanup.enter_context(stream_reads().kept_alive(self.staged.read_id))
        return form

    async def keep_for_resume(self, *, received: bool = True) -> None:
        """Keep what arrived for the sender's next attempt."""
        if self.staged is not None:
            await asyncio.to_thread(self.staged.keep_for_resume, received=received)

    def _stage(self, fields: dict[str, Any], part: UploadFile) -> StagedUpload | None:
        """Receive *part* into the bucket; the endpoint reports what is wrong."""
        if self.staged is not None:
            return None
        try:
            size, offset = int(fields.get("size") or 0), int(fields.get("offset") or 0)
            if (
                size < STAGED_MIN_SIZE
                or not 0 <= offset < size
                or str(fields.get("compressed", "")).lower() == "true"
            ):
                return None
            path, location = self._destination(fields, part.filename or "", size)
        except (HSyncError, ValueError):
            return None
        bucket = self.path_params["bucket"]
        try:
            release_stalled_upload(location)
            staging = str(new_staging_path(_staging_directory(bucket, location)))
            if offset:
                partial = transfer_sidecar(location, PARTIAL_DOWNLOAD_SUFFIX)
                if os.path.getsize(partial) != offset:
                    return None
                # Taking the file away keeps a second attempt from appending to it.
                os.rename(partial, staging)
            staged = StagedUpload(
                part,
                bucket=bucket,
                path=path,
                location=location,
                staging=staging,
                offset=offset,
                expected=size,
            )
        except OSError as exc:
            log.debug(f'Upload of "{bucket}/{path}" not staged: {exc}')
            return None
        self.staged = staged
        self.cleanup.callback(staged.remove)
        if not os.path.lexists(location):
            self._share(staged, fields, bucket=bucket, path=path, offset=offset, size=size)
        return staged

    def _destination(self, fields: dict[str, Any], filename: str, size: int) -> tuple[str, str]:
        """The bucket-relative and the absolute path of a file the caller may write."""
        from .upload import reject_covered_by_tree_delete, require_storable_filename

        token = bearer_credentials(self.scope["headers"])
        if token is None:
            raise ValueError("No credentials")
        ctx = verify_token(token, get_auth_store())
        if ctx.role == "admin" and not admin_network_allowed(get_request_address(self)):
            raise ForbiddenError
        bucket, directory = self.path_params["bucket"], str(fields.get("path") or "")
        check_bucket_access(bucket, ctx)
        check_session_cid(bucket, str(fields.get("cid", "")), ctx)
        enforce_size_cap(size, get_max_upload_size())
        ensure_disk_space(size)
        require_storable_filename(filename)
        location = f"{require_within_bucket(bucket, directory)}/{filename}"
        reject_covered_by_tree_delete(location, directory, filename)
        return (f"{directory}/{filename}" if directory else filename), location

    def _share(
        self,
        staged: StagedUpload,
        fields: dict[str, Any],
        *,
        bucket: str,
        path: str,
        offset: int,
        size: int,
    ) -> None:
        """Announce a new file to the devices that read early."""
        staged.read_id = stream_reads().open_upload(
            bucket=bucket,
            path=path,
            origin=fields["cid"],
            source=staged.staging,
            size=size,
            sha256sum=str(fields.get("sha256sum", "")),
            available=offset - offset % STREAM_BLOCK_SIZE,
        )
        if staged.read_id is not None:
            log.debug(f'Sharing the upload of "{bucket}/{path}" while it arrives')
            self.cleanup.callback(self._stop_sharing, staged.read_id)

    def _stop_sharing(self, read_id: str) -> None:
        """Without effect once the file is committed."""
        if self._received:
            stream_reads().discard(read_id)
        else:
            # The connection was lost: the sender tries again, and the readers
            # keep the blocks they already hold.
            stream_reads().suspend(read_id)


class StagedUploadRoute(APIRoute):
    """The upload route: a large file part is received into its bucket."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Wrap the ordinary handler, which parses the form and calls the endpoint."""
        handler = super().get_route_handler()

        async def receive(request: Request) -> Response:
            staging = _StagingRequest(request.scope, request.receive)
            with staging.cleanup:
                try:
                    return await handler(staging)
                except RateLimitExceeded:
                    # Counted only after the body arrived; the sender tries again.
                    await staging.keep_for_resume()
                    raise
                except Exception:
                    # Refused before the endpoint used the file: the earlier
                    # attempts are still good. Without effect afterwards.
                    await staging.keep_for_resume(received=False)
                    raise

        return receive

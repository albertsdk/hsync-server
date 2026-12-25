# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""The server's early-transfer sessions and their early readers (ADR-0070, ADR-0071).

One registry each per process. It is in memory by design: a restart ends the sessions,
the sender falls back to the ordinary upload and the leftover staging files are
removed at startup.

Consumers: ``hsync_server.api.files.streams``,
``hsync_server.api.files.staged_upload``, ``hsync_server.api.events``,
``hsync_server.storage_quota`` and the application lifespan.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from pathlib import Path
from typing import Any

from hsync_common.stream_reads import StreamReads
from hsync_common.stream_store import StreamSession, StreamStore, remove_stream_staging
from loguru import logger as log

__all__ = [
    "bind_event_loop",
    "remove_leftover_staging",
    "session_frames_sent",
    "stream_reads",
    "stream_sessions",
]

# A device streams a couple of files at a time and an account may own several.
MAX_SESSIONS_PER_ACCOUNT = 8
MAX_SESSIONS_PER_BUCKET = 32
# Separate from the download slots, so early copies never take one from a download.
MAX_CONCURRENT_READS = 4

_loop: asyncio.AbstractEventLoop | None = None
_last_frame: dict[str, Future[None]] = {}


def bind_event_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Record the loop of the WebSocket connections; frames start on any thread."""
    global _loop
    _loop = loop


def _publish(bucket: str, frame: dict[str, Any], origin_cid: str) -> None:
    from hsync_server.api.connection_manager import bucket_manager

    manager = bucket_manager.buckets.get(bucket)
    if manager is None or _loop is None or _loop.is_closed():
        return
    _last_frame[bucket] = asyncio.run_coroutine_threadsafe(
        manager.send_stream_frame(frame, origin_cid), _loop
    )


async def session_frames_sent(bucket: str) -> None:
    """Wait for the frames published so far, so that a file event follows them."""
    sent = _last_frame.pop(bucket, None)
    if sent is not None:
        await asyncio.wrap_future(sent)


def _log_end(session: StreamSession, reason: str) -> None:
    log.debug(f'Transfer session for "{session.bucket}/{session.path}" ended: {reason}')


def _has_readers(bucket: str, origin_cid: str) -> bool:
    from hsync_server.api.connection_manager import bucket_manager

    manager = bucket_manager.buckets.get(bucket)
    return manager is not None and any(
        entry.reads_early and cid != origin_cid
        for cid, entry in list(manager.active_connections.items())
    )


_reads = StreamReads(_publish, max_concurrent=MAX_CONCURRENT_READS, audience=_has_readers)
_store = StreamStore(
    max_per_owner=MAX_SESSIONS_PER_ACCOUNT,
    max_per_bucket=MAX_SESSIONS_PER_BUCKET,
    reads=_reads,
    on_end=_log_end,
)


def stream_sessions() -> StreamStore:
    """The process-wide session registry."""
    return _store


def stream_reads() -> StreamReads:
    """What other devices may read of those sessions."""
    return _reads


def remove_leftover_staging(buckets_path: str) -> None:
    """Delete the staging files of the sessions a previous process held."""
    try:
        buckets = [entry for entry in Path(buckets_path).iterdir() if entry.is_dir()]
    except OSError:
        return
    removed = sum(remove_stream_staging(bucket) for bucket in buckets)
    if removed:
        log.info(f"Removed {removed} unfinished transfer session file(s)")

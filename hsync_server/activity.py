# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Recent server activity for the admin console: one hour of samples.

Every ``SAMPLE_INTERVAL_S`` the sampler records the live WebSocket sessions,
the sync API requests answered since the previous sample (and how many of them
failed with a 5xx), and the free space on the buckets volume. The samples live
in memory: they describe this process, so a restart starts a new hour. Long-term
monitoring belongs to the Prometheus endpoint.

Admin, console and health traffic is not counted: the chart shows what clients
do, not the console's own polling.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass

from hsync_common.disk import disk_usage
from hsync_common.protocol.rest import REST_API_PREFIX
from loguru import logger as log
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from hsync_server.api.connection_manager import bucket_manager
from hsync_server.config import get_buckets_path

__all__ = [
    "SAMPLE_COUNT",
    "SAMPLE_INTERVAL_S",
    "ActivityMiddleware",
    "ActivityRecorder",
    "ActivitySample",
    "activity",
    "is_counted",
    "run_periodic_sampling",
]

SAMPLE_INTERVAL_S = 30
SAMPLE_COUNT = 120  # one hour

_COUNTED_PREFIX = f"{REST_API_PREFIX}/"
_ADMIN_PREFIX = f"{REST_API_PREFIX}/admin/"


@dataclass(frozen=True, slots=True)
class ActivitySample:
    at: int
    connections: int
    requests: int
    errors: int
    free_bytes: int | None


class ActivityRecorder:
    """Request counters since the last sample, and the ring of samples.

    Only the event loop touches it (the middleware and the sampling task), so
    it needs no lock.
    """

    def __init__(self, maxlen: int = SAMPLE_COUNT) -> None:
        self._samples: deque[ActivitySample] = deque(maxlen=maxlen)
        self._requests = 0
        self._errors = 0

    def count(self, status: int) -> None:
        self._requests += 1
        if status >= 500:
            self._errors += 1

    def sample(self, *, at: int, connections: int, free_bytes: int | None) -> ActivitySample:
        """Close the current interval: record it and start counting anew."""
        taken = ActivitySample(
            at=at,
            connections=connections,
            requests=self._requests,
            errors=self._errors,
            free_bytes=free_bytes,
        )
        self._samples.append(taken)
        self._requests = 0
        self._errors = 0
        return taken

    def samples(self) -> list[ActivitySample]:
        """Oldest first."""
        return list(self._samples)

    def clear(self) -> None:
        self._samples.clear()
        self._requests = 0
        self._errors = 0


activity = ActivityRecorder()


def is_counted(path: str) -> bool:
    """True for the sync API a client uses: not the admin API, not the console."""
    return path.startswith(_COUNTED_PREFIX) and not path.startswith(_ADMIN_PREFIX)


class ActivityMiddleware:
    """Pure ASGI middleware: count each answered sync API request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not is_counted(scope["path"]):
            await self.app(scope, receive, send)
            return
        answered: list[int] = []

        async def capture(message: Message) -> None:
            if message["type"] == "http.response.start":
                answered.append(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            activity.count(answered[0] if answered else 500)


def _free_bytes() -> int | None:
    try:
        return disk_usage(get_buckets_path()).free
    except OSError:
        return None


async def run_periodic_sampling(
    stop: asyncio.Event, *, interval_s: float = SAMPLE_INTERVAL_S
) -> None:
    """Take a sample every *interval_s* until *stop* is set.

    A failed sample is logged and skipped: the console chart must never take
    the server down with it.
    """
    while True:
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_s)
            return
        except TimeoutError:
            pass
        try:
            activity.sample(
                at=int(time.time()),
                connections=len(bucket_manager.connections()),
                free_bytes=await asyncio.to_thread(_free_bytes),
            )
        except Exception as exc:
            log.warning(f"Activity sample failed: {exc}")

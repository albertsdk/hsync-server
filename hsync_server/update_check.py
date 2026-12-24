# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Release check: whether a newer hsync-server release is published (ADR-0068).

Discovery only: the server never downloads or installs anything, because each
distribution channel (image, ``.deb``, ``.rpm``, binary, PyPI) has its own
upgrade path. The lookup is the shared ``releases/latest`` redirect of
``hsync_common.releases``, against the pinned :data:`LATEST_RELEASE_URL`.

The answer lives in memory: a restart checks again, which is the "at startup"
check. With ``HSYNC_UPDATE_CHECK`` on, :func:`run_periodic_check` checks at
startup and then :data:`CHECK_INTERVAL_S` after the last answer; a check from
the console counts as that answer, so on its own the server asks GitHub at most
once a day.

Consumers: ``hsync_server.main`` (starts the loop),
``hsync_server.api.admin_server`` (the console's view and button).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Final

from hsync_common.releases import fetch_latest_release, is_newer
from loguru import logger as log

from hsync_server.config import get_update_check
from hsync_server.constants import HSYNC_VERSION

__all__ = [
    "CHECK_INTERVAL_S",
    "LATEST_RELEASE_URL",
    "RELEASES_URL",
    "UpdateStatus",
    "check_now",
    "release_url",
    "run_periodic_check",
    "status",
]

RELEASES_URL: Final[str] = "https://github.com/albertsdk/hsync-server/releases"
LATEST_RELEASE_URL: Final[str] = f"{RELEASES_URL}/latest"
CHECK_INTERVAL_S: Final[float] = 24 * 60 * 60
TIMEOUT_S: Final[float] = 10.0
# How often the loop looks at the setting, so enabling it from the console
# takes effect within a minute instead of at the next restart.
_TICK_S: Final[float] = 60.0


@dataclass(frozen=True)
class UpdateStatus:
    latest: str | None
    """Newest release found by a successful check; kept when a later one fails."""
    checked_at: float | None
    """When the last check answered (Unix time), successful or not."""
    failed: bool
    """The last check could not read the newest release."""

    @property
    def update_available(self) -> bool:
        return self.latest is not None and is_newer(HSYNC_VERSION, self.latest)


_status = UpdateStatus(latest=None, checked_at=None, failed=False)
# Monotonic time of the last answer: the schedule must not follow wall-clock jumps.
_answered_mono: float | None = None
_inflight: asyncio.Task[UpdateStatus] | None = None


def status() -> UpdateStatus:
    return _status


def release_url(version: str) -> str:
    """The release page of *version* (a normalized ``1.2.3`` from the lookup)."""
    return f"{RELEASES_URL}/tag/v{version}"


async def _check() -> UpdateStatus:
    global _status, _answered_mono
    try:
        latest = await asyncio.to_thread(fetch_latest_release, LATEST_RELEASE_URL, TIMEOUT_S)
    finally:
        # Even an unexpected error spends the interval: no retry every tick.
        _answered_mono = time.monotonic()
    if latest is None:
        _status = UpdateStatus(latest=_status.latest, checked_at=time.time(), failed=True)
        log.info(f"Release check: could not read the newest release from {LATEST_RELEASE_URL}")
    else:
        _status = UpdateStatus(latest=latest, checked_at=time.time(), failed=False)
        if _status.update_available:
            log.info(
                f"Release check: hsync-server {latest} is available "
                f"(running {HSYNC_VERSION}): {release_url(latest)}"
            )
        else:
            log.info(f"Release check: hsync-server {HSYNC_VERSION} is up to date")
    return _status


async def check_now() -> UpdateStatus:
    """Ask GitHub now and return the answer.

    Concurrent callers share one request, and a caller that goes away (a closed
    browser tab) does not cancel it for the others.
    """
    global _inflight
    if _inflight is None or _inflight.done():
        _inflight = asyncio.create_task(_check())
    return await asyncio.shield(_inflight)


def _due() -> bool:
    return _answered_mono is None or time.monotonic() - _answered_mono >= CHECK_INTERVAL_S


async def run_periodic_check(stop: asyncio.Event, *, tick_s: float = _TICK_S) -> None:
    """While ``HSYNC_UPDATE_CHECK`` is on, check when due, until *stop* is set.

    A failure is logged instead of ending the loop.
    """
    while True:
        if get_update_check() and _due():
            try:
                await check_now()
            except Exception as exc:
                log.warning(f"Release check failed: {exc}")
        try:
            await asyncio.wait_for(stop.wait(), timeout=tick_s)
            return
        except TimeoutError:
            continue

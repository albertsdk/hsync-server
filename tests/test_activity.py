# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Activity samples behind the console's charts.

Consumers: hsync-server maintainers (``hsync_server/activity.py``,
``GET /api/v1/admin/activity``).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator

import pytest
from hsync_common.protocol.rest import (
    REST_ADMIN_ACTIVITY_PATH,
    REST_ADMIN_OVERVIEW_PATH,
    REST_TIME_PATH,
)
from httpx import ASGITransport, AsyncClient

from hsync_server import activity as activity_module
from hsync_server.activity import (
    ActivityMiddleware,
    ActivityRecorder,
    activity,
    is_counted,
    run_periodic_sampling,
)
from hsync_server.main import app


@pytest.fixture
async def admin(test_headers) -> AsyncGenerator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test", headers=test_headers
    ) as client:
        yield client


class TestRecorder:
    def test_a_sample_closes_the_interval(self):
        recorder = ActivityRecorder()
        for status in (200, 404, 500, 503):
            recorder.count(status)
        first = recorder.sample(at=10, connections=2, free_bytes=99)
        assert (first.requests, first.errors, first.connections, first.free_bytes) == (4, 2, 2, 99)
        second = recorder.sample(at=40, connections=0, free_bytes=None)
        assert (second.requests, second.errors) == (0, 0)
        assert [s.at for s in recorder.samples()] == [10, 40]

    def test_keeps_only_the_most_recent_samples(self):
        recorder = ActivityRecorder(maxlen=3)
        for at in range(5):
            recorder.sample(at=at, connections=0, free_bytes=None)
        assert [s.at for s in recorder.samples()] == [2, 3, 4]


@pytest.mark.parametrize(
    ("path", "counted"),
    [
        ("/api/v1/buckets/photos/files", True),
        (REST_TIME_PATH, True),
        (REST_ADMIN_OVERVIEW_PATH, False),
        ("/admin/", False),
        ("/health", False),
        ("/api/v10", False),
    ],
)
def test_only_the_sync_api_is_counted(path, counted):
    assert is_counted(path) is counted


async def test_a_crash_counts_as_a_server_error():
    async def crashing(scope, receive, send):
        raise RuntimeError("boom")

    middleware = ActivityMiddleware(crashing)
    with pytest.raises(RuntimeError):
        await middleware({"type": "http", "path": REST_TIME_PATH}, None, None)
    taken = activity.sample(at=1, connections=0, free_bytes=None)
    assert (taken.requests, taken.errors) == (1, 1)


async def test_the_endpoint_reports_counted_requests(admin):
    await admin.get(REST_TIME_PATH)
    await admin.get(REST_ADMIN_OVERVIEW_PATH)  # the console's own polling
    activity.sample(at=1_700_000_000, connections=3, free_bytes=1024)
    body = (await admin.get(REST_ADMIN_ACTIVITY_PATH)).json()
    assert body["interval_seconds"] == activity_module.SAMPLE_INTERVAL_S
    assert body["samples"] == [
        {"at": 1_700_000_000, "connections": 3, "requests": 1, "errors": 0, "free_bytes": 1024}
    ]


async def test_the_endpoint_is_admin_only():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        assert (await client.get(REST_ADMIN_ACTIVITY_PATH)).status_code == 401


async def test_sampling_runs_until_stopped(monkeypatch):
    monkeypatch.setattr(activity_module, "_free_bytes", lambda: 42)
    stop = asyncio.Event()
    task = asyncio.create_task(run_periodic_sampling(stop, interval_s=0.01))
    for _ in range(100):
        if activity.samples():
            break
        await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, timeout=1)
    assert activity.samples()
    assert activity.samples()[0].free_bytes == 42


async def test_a_failed_sample_does_not_stop_sampling(monkeypatch):
    calls = 0

    def flaky() -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("volume gone")
        return 7

    monkeypatch.setattr(activity_module, "_free_bytes", flaky)
    stop = asyncio.Event()
    task = asyncio.create_task(run_periodic_sampling(stop, interval_s=0.01))
    for _ in range(100):
        if activity.samples():
            break
        await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, timeout=1)
    assert activity.samples()[0].free_bytes == 7

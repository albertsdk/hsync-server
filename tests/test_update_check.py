# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Release check (ADR-0068): the admin view, the on-demand check and the schedule.

The GitHub lookup is replaced by a stand-in: these tests never leave the machine.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncGenerator, Callable, Iterator

import pytest
from hsync_common.protocol.rest import (
    REST_ADMIN_CONFIG_PATH,
    REST_ADMIN_UPDATE_CHECK_PATH,
    REST_ADMIN_UPDATE_PATH,
)
from httpx import ASGITransport, AsyncClient

from hsync_server import update_check
from hsync_server.auth_store import get_auth_store
from hsync_server.config import get_settings
from hsync_server.constants import HSYNC_VERSION
from hsync_server.main import app

NEWER = "999.0.0"


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch) -> Iterator[None]:
    """Every test starts before any check, and leaves no answer behind."""
    monkeypatch.setattr(
        update_check,
        "_status",
        update_check.UpdateStatus(latest=None, checked_at=None, failed=False),
    )
    monkeypatch.setattr(update_check, "_answered_mono", None)
    monkeypatch.setattr(update_check, "_inflight", None)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def lookups(monkeypatch) -> Callable[[str | None], list[tuple[str, float]]]:
    """Answer every lookup with *latest* (None = offline); return the calls made."""

    def install(latest: str | None) -> list[tuple[str, float]]:
        calls: list[tuple[str, float]] = []

        def fake(url: str, timeout: float) -> str | None:
            calls.append((url, timeout))
            return latest

        monkeypatch.setattr(update_check, "fetch_latest_release", fake)
        return calls

    return install


@pytest.fixture
async def admin(test_headers) -> AsyncGenerator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test", headers=test_headers
    ) as client:
        yield client


@pytest.fixture
async def anonymous() -> AsyncGenerator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        yield client


class TestAdminView:
    async def test_before_any_check_nothing_is_known(self, admin, lookups):
        calls = lookups(NEWER)
        body = (await admin.get(REST_ADMIN_UPDATE_PATH)).json()
        assert body == {
            "current_version": HSYNC_VERSION,
            "latest_version": None,
            "update_available": False,
            "release_url": None,
            "checked_at": None,
            "failed": False,
            "automatic": False,
        }
        assert calls == []  # reading the view never asks GitHub

    async def test_a_check_reports_a_newer_release(self, admin, lookups):
        calls = lookups(NEWER)
        body = (await admin.post(REST_ADMIN_UPDATE_CHECK_PATH)).json()
        assert body["latest_version"] == NEWER
        assert body["update_available"] is True
        assert (
            body["release_url"]
            == f"https://github.com/albertsdk/hsync-server/releases/tag/v{NEWER}"
        )
        assert body["failed"] is False
        assert isinstance(body["checked_at"], int)
        assert calls == [(update_check.LATEST_RELEASE_URL, update_check.TIMEOUT_S)]
        assert (await admin.get(REST_ADMIN_UPDATE_PATH)).json() == body

    async def test_the_running_release_is_up_to_date(self, admin, lookups):
        lookups(HSYNC_VERSION)
        body = (await admin.post(REST_ADMIN_UPDATE_CHECK_PATH)).json()
        assert body["latest_version"] == HSYNC_VERSION
        assert body["update_available"] is False

    async def test_a_failed_check_keeps_the_release_already_found(self, admin, lookups):
        lookups(NEWER)
        await admin.post(REST_ADMIN_UPDATE_CHECK_PATH)
        lookups(None)
        body = (await admin.post(REST_ADMIN_UPDATE_CHECK_PATH)).json()
        assert body["failed"] is True
        assert body["latest_version"] == NEWER
        assert body["update_available"] is True

    async def test_a_failure_before_any_success_reports_no_release(self, admin, lookups):
        lookups(None)
        body = (await admin.post(REST_ADMIN_UPDATE_CHECK_PATH)).json()
        assert body["failed"] is True
        assert body["latest_version"] is None
        assert body["update_available"] is False
        assert body["checked_at"] is not None

    async def test_automatic_follows_the_setting_changed_from_the_console(self, admin):
        changed = await admin.patch(
            REST_ADMIN_CONFIG_PATH, json={"values": {"HSYNC_UPDATE_CHECK": True}}
        )
        assert changed.status_code == 200
        assert (await admin.get(REST_ADMIN_UPDATE_PATH)).json()["automatic"] is True


class TestAdminOnly:
    @pytest.mark.parametrize(
        ("method", "path"),
        [("GET", REST_ADMIN_UPDATE_PATH), ("POST", REST_ADMIN_UPDATE_CHECK_PATH)],
    )
    async def test_a_client_token_is_forbidden(self, anonymous, lookups, method, path):
        calls = lookups(NEWER)
        _, token = get_auth_store().create_account("alice", "client", None)
        response = await anonymous.request(
            method, path, headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 403
        assert calls == []

    @pytest.mark.parametrize(
        ("method", "path"),
        [("GET", REST_ADMIN_UPDATE_PATH), ("POST", REST_ADMIN_UPDATE_CHECK_PATH)],
    )
    async def test_no_credential_is_unauthenticated(self, anonymous, lookups, method, path):
        calls = lookups(NEWER)
        assert (await anonymous.request(method, path)).status_code == 401
        assert calls == []


async def test_concurrent_checks_share_one_lookup(monkeypatch):
    release = threading.Event()
    calls: list[str] = []

    def slow(url: str, timeout: float) -> str:
        calls.append(url)
        release.wait(5)
        return NEWER

    monkeypatch.setattr(update_check, "fetch_latest_release", slow)
    pending = [asyncio.create_task(update_check.check_now()) for _ in range(3)]
    await asyncio.sleep(0.05)
    release.set()
    answers = await asyncio.gather(*pending)
    assert calls == [update_check.LATEST_RELEASE_URL]
    assert {answer.latest for answer in answers} == {NEWER}


class TestSchedule:
    async def _run(self, ticks: int) -> None:
        """Run the loop for about *ticks* ticks of 10 ms, then stop it."""
        stop = asyncio.Event()
        task = asyncio.create_task(update_check.run_periodic_check(stop, tick_s=0.01))
        await asyncio.sleep(0.01 * ticks)
        stop.set()
        await asyncio.wait_for(task, 5)

    async def test_off_by_default_it_never_asks(self, lookups):
        calls = lookups(NEWER)
        await self._run(5)
        assert calls == []

    async def test_on_it_checks_at_startup_then_waits_a_day(self, lookups, monkeypatch):
        monkeypatch.setenv("HSYNC_UPDATE_CHECK", "true")
        calls = lookups(NEWER)
        await self._run(5)
        assert len(calls) == 1
        assert update_check.status().latest == NEWER

        # Age the last answer instead of patching the clock asyncio itself runs on.
        answered = time.monotonic() - update_check.CHECK_INTERVAL_S + 60
        monkeypatch.setattr(update_check, "_answered_mono", answered)
        await self._run(5)
        assert len(calls) == 1

        monkeypatch.setattr(update_check, "_answered_mono", answered - 60)
        await self._run(5)
        assert len(calls) == 2

    async def test_a_check_on_demand_counts_as_the_daily_one(self, lookups, monkeypatch):
        monkeypatch.setenv("HSYNC_UPDATE_CHECK", "true")
        calls = lookups(NEWER)
        await update_check.check_now()
        await self._run(5)
        assert len(calls) == 1

    async def test_a_failing_lookup_does_not_end_the_loop(self, monkeypatch):
        monkeypatch.setenv("HSYNC_UPDATE_CHECK", "true")
        calls: list[str] = []

        def broken(url: str, timeout: float) -> str:
            calls.append(url)
            raise RuntimeError("boom")

        monkeypatch.setattr(update_check, "fetch_latest_release", broken)
        stop = asyncio.Event()
        task = asyncio.create_task(update_check.run_periodic_check(stop, tick_s=0.01))
        await asyncio.sleep(0.05)
        assert not task.done()
        stop.set()
        await asyncio.wait_for(task, 5)
        assert len(calls) == 1  # the failed attempt still spent the interval

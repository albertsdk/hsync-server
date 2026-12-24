# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Web admin console sessions (ADR-0067).

The console logs in by exchanging an admin token for an ``HttpOnly`` session
cookie. These tests drive the session endpoints and the admin API over ASGI and
check what a browser observes: the cookie it receives, the requests the cookie
authorizes, the CSRF and network gates, and that the account behind a session is
re-checked on every request.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from fastapi import FastAPI
from hsync_common.protocol.rest import (
    ADMIN_SESSION_COOKIE,
    HEADER_ADMIN_BACKGROUND,
    HEADER_ADMIN_CSRF,
    REST_ADMIN_CLIENTS_PATH,
    REST_ADMIN_SESSION_PATH,
)
from httpx import ASGITransport, AsyncClient

from hsync_server.admin_sessions import (
    SESSION_ABSOLUTE_SECONDS,
    SESSION_IDLE_SECONDS,
    SESSION_MAX_COUNT,
    AdminSessionStore,
    admin_sessions,
)
from hsync_server.api import admin as admin_api
from hsync_server.api import admin_session
from hsync_server.auth import console_network_allowed
from hsync_server.auth_store import get_auth_store
from hsync_server.config import get_settings
from hsync_server.error_handlers import register_exception_handlers

LOOPBACK = ("127.0.0.1", 50000)
REMOTE = ("192.0.2.10", 50000)


def _console_app() -> FastAPI:
    from slowapi.errors import RateLimitExceeded

    from hsync_server.middleware import DefaultRateLimitMiddleware
    from hsync_server.rate_limiter import limiter, rate_limit_exceeded_handler

    app = FastAPI()
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)  # type: ignore[arg-type]
    register_exception_handlers(app)
    app.include_router(admin_session.session_router)
    app.include_router(admin_api.admin_router)
    app.add_middleware(
        DefaultRateLimitMiddleware,
        routes=[
            route
            for router in (
                admin_session.session_router,
                admin_api.admin_router,
            )
            for route in router.routes
        ],
    )
    return app


def _client(peer: tuple[str, int] = LOOPBACK) -> AsyncClient:
    # https: the session cookie is Secure, so the cookie jar sends it only there.
    return AsyncClient(
        transport=ASGITransport(app=_console_app(), client=peer), base_url="https://test"
    )


@pytest.fixture
async def browser() -> AsyncGenerator[AsyncClient]:
    async with _client() as client:
        yield client


async def _login(client: AsyncClient, token: str) -> dict[str, object]:
    response = await client.post(REST_ADMIN_SESSION_PATH, json={"token": token})
    assert response.status_code == 201, response.text
    return response.json()


def _set_networks(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("HSYNC_ADMIN_ALLOWED_NETWORKS", value)
    get_settings.cache_clear()


class TestConsoleNetworkGate:
    def test_empty_admin_networks_mean_loopback_only(self):
        assert console_network_allowed("127.0.0.1")
        assert console_network_allowed("::1")
        assert not console_network_allowed("192.0.2.10")
        assert not console_network_allowed("unknown")

    def test_listed_networks_replace_loopback(self, monkeypatch):
        _set_networks(monkeypatch, "192.0.2.0/24")
        assert console_network_allowed("192.0.2.10")
        assert not console_network_allowed("127.0.0.1")


class TestSessionStore:
    def test_lookup_returns_the_session_and_never_keeps_the_raw_id(self):
        store = AdminSessionStore()
        session_id, session = store.create("acc", 1)
        assert store.lookup(session_id) is session
        assert session_id not in store._sessions
        assert store.lookup("not-a-session") is None

    def test_idle_session_expires(self):
        now = [1000.0]
        store = AdminSessionStore(clock=lambda: now[0])
        session_id, _ = store.create("acc", 1)
        now[0] += SESSION_IDLE_SECONDS - 1
        assert store.lookup(session_id) is not None
        now[0] += SESSION_IDLE_SECONDS - 1
        assert store.lookup(session_id) is not None, "activity refreshes the idle deadline"
        now[0] += SESSION_IDLE_SECONDS
        assert store.lookup(session_id) is None

    def test_background_lookup_leaves_the_idle_deadline(self):
        now = [1000.0]
        store = AdminSessionStore(clock=lambda: now[0])
        session_id, _ = store.create("acc", 1)
        now[0] += SESSION_IDLE_SECONDS - 1
        assert store.lookup(session_id, touch=False) is not None
        now[0] += 2
        assert store.lookup(session_id, touch=False) is None

    def test_active_session_still_ends_at_its_absolute_lifetime(self):
        now = [1000.0]
        store = AdminSessionStore(clock=lambda: now[0])
        session_id, _ = store.create("acc", 1)
        while now[0] < 1000.0 + SESSION_ABSOLUTE_SECONDS - SESSION_IDLE_SECONDS:
            now[0] += SESSION_IDLE_SECONDS / 2
            assert store.lookup(session_id) is not None
        now[0] = 1000.0 + SESSION_ABSOLUTE_SECONDS
        assert store.lookup(session_id) is None

    def test_capacity_evicts_the_least_recently_used(self):
        now = [1000.0]
        store = AdminSessionStore(clock=lambda: now[0])
        ids = []
        for _ in range(SESSION_MAX_COUNT):
            now[0] += 1
            ids.append(store.create("acc", 1)[0])
        now[0] += 1
        assert store.lookup(ids[0]) is not None  # ids[1] is now the least recent
        store.create("acc", 1)
        assert store.lookup(ids[0]) is not None
        assert store.lookup(ids[1]) is None
        assert len(store._sessions) == SESSION_MAX_COUNT

    def test_revoke_ends_the_session(self):
        store = AdminSessionStore()
        session_id, _ = store.create("acc", 1)
        store.revoke(session_id)
        assert store.lookup(session_id) is None


class TestLogin:
    async def test_login_sets_a_hardened_session_cookie(self, browser, test_token):
        response = await browser.post(REST_ADMIN_SESSION_PATH, json={"token": test_token})
        assert response.status_code == 201
        body = response.json()
        assert body["account_name"]
        assert body["csrf_token"]
        assert body["idle_timeout_seconds"] == SESSION_IDLE_SECONDS
        cookie = response.headers["set-cookie"]
        assert cookie.startswith(f"{ADMIN_SESSION_COOKIE}=")
        for flag in ("HttpOnly", "Secure", "SameSite=strict", "Path=/"):
            assert flag.lower() in cookie.lower()
        assert test_token not in cookie

    async def test_invalid_token_is_refused(self, browser):
        response = await browser.post(REST_ADMIN_SESSION_PATH, json={"token": "hs_x_y"})
        assert response.status_code == 401
        assert ADMIN_SESSION_COOKIE not in response.cookies

    async def test_client_token_is_refused(self, browser):
        _, token = get_auth_store().create_account("alice", "client", None)
        response = await browser.post(REST_ADMIN_SESSION_PATH, json={"token": token})
        assert response.status_code == 403
        assert ADMIN_SESSION_COOKIE not in response.cookies

    async def test_rotated_out_key_in_its_grace_window_is_refused(self, browser):
        account_id, old_token = get_auth_store().create_account("ops", "admin", None)
        new_token = get_auth_store().rotate_key(account_id, grace_seconds=3600)
        response = await browser.post(REST_ADMIN_SESSION_PATH, json={"token": old_token})
        assert response.status_code == 403
        assert ADMIN_SESSION_COOKIE not in response.cookies
        await _login(browser, new_token)

    async def test_login_outside_console_networks_is_refused(self, test_token):
        async with _client(REMOTE) as remote:
            response = await remote.post(REST_ADMIN_SESSION_PATH, json={"token": test_token})
        assert response.status_code == 403
        assert ADMIN_SESSION_COOKIE not in response.cookies

    async def test_login_from_a_listed_network_is_accepted(self, monkeypatch, test_token):
        _set_networks(monkeypatch, "192.0.2.0/24")
        async with _client(REMOTE) as remote:
            await _login(remote, test_token)


class TestCookieAuthorizesTheAdminApi:
    async def test_safe_request_needs_only_the_cookie(self, browser, test_token):
        await _login(browser, test_token)
        response = await browser.get(REST_ADMIN_CLIENTS_PATH)
        assert response.status_code == 200
        assert response.json()["clients"]

    async def test_session_info_recovers_the_csrf_token(self, browser, test_token):
        login = await _login(browser, test_token)
        response = await browser.get(REST_ADMIN_SESSION_PATH)
        assert response.status_code == 200
        assert response.json()["csrf_token"] == login["csrf_token"]

    async def test_unsafe_request_without_csrf_is_refused(self, browser, test_token):
        await _login(browser, test_token)
        response = await browser.post(REST_ADMIN_CLIENTS_PATH, json={"name": "bob"})
        assert response.status_code == 403
        assert get_auth_store().resolve_account("bob") is None

    async def test_unsafe_request_with_a_wrong_csrf_is_refused(self, browser, test_token):
        await _login(browser, test_token)
        response = await browser.post(
            REST_ADMIN_CLIENTS_PATH, json={"name": "bob"}, headers={HEADER_ADMIN_CSRF: "nope"}
        )
        assert response.status_code == 403

    async def test_unsafe_request_with_csrf_is_accepted(self, browser, test_token):
        login = await _login(browser, test_token)
        response = await browser.post(
            REST_ADMIN_CLIENTS_PATH,
            json={"name": "bob"},
            headers={HEADER_ADMIN_CSRF: str(login["csrf_token"])},
        )
        assert response.status_code == 201

    async def test_background_request_does_not_count_as_activity(self, browser, test_token):
        await _login(browser, test_token)
        (session,) = admin_sessions._sessions.values()
        session.last_seen_at -= 60
        seen = session.last_seen_at
        response = await browser.get(
            REST_ADMIN_CLIENTS_PATH, headers={HEADER_ADMIN_BACKGROUND: "1"}
        )
        assert response.status_code == 200
        assert session.last_seen_at == seen
        await browser.get(REST_ADMIN_CLIENTS_PATH)
        assert session.last_seen_at > seen

    async def test_no_cookie_and_no_bearer_is_unauthenticated(self, browser):
        response = await browser.get(REST_ADMIN_CLIENTS_PATH)
        assert response.status_code == 401

    async def test_unknown_session_is_unauthenticated(self, browser):
        browser.cookies.set(ADMIN_SESSION_COOKIE, "forged", domain="test")
        response = await browser.get(REST_ADMIN_CLIENTS_PATH)
        assert response.status_code == 401

    async def test_bearer_takes_precedence_over_the_cookie(self, browser, test_token):
        browser.cookies.set(ADMIN_SESSION_COOKIE, "forged", domain="test")
        response = await browser.get(
            REST_ADMIN_CLIENTS_PATH, headers={"Authorization": f"Bearer {test_token}"}
        )
        assert response.status_code == 200

    async def test_session_is_refused_once_the_network_is_no_longer_allowed(
        self, monkeypatch, test_token
    ):
        _set_networks(monkeypatch, "192.0.2.0/24")
        async with _client(REMOTE) as remote:
            await _login(remote, test_token)
            _set_networks(monkeypatch, "198.51.100.0/24")
            response = await remote.get(REST_ADMIN_CLIENTS_PATH)
        assert response.status_code == 403

    async def test_disabled_console_ignores_the_cookie(self, browser, monkeypatch, test_token):
        await _login(browser, test_token)
        monkeypatch.setenv("HSYNC_WEBUI_ENABLED", "false")
        get_settings.cache_clear()
        response = await browser.get(REST_ADMIN_CLIENTS_PATH)
        assert response.status_code == 401


class TestAccountIsRecheckedEveryRequest:
    async def _second_admin_session(self, browser: AsyncClient) -> tuple[str, str]:
        account_id, token = get_auth_store().create_account("ops", "admin", None)
        login = await _login(browser, token)
        return account_id, str(login["csrf_token"])

    async def test_disabled_account_loses_its_session(self, browser):
        account_id, _ = await self._second_admin_session(browser)
        get_auth_store().disable(account_id)
        assert (await browser.get(REST_ADMIN_CLIENTS_PATH)).status_code == 401
        get_auth_store().enable(account_id)
        assert (await browser.get(REST_ADMIN_CLIENTS_PATH)).status_code == 401, (
            "a refused session is revoked, not suspended"
        )

    async def test_rotated_key_ends_the_session(self, browser):
        account_id, _ = await self._second_admin_session(browser)
        get_auth_store().rotate_key(account_id)
        assert (await browser.get(REST_ADMIN_CLIENTS_PATH)).status_code == 401

    async def test_expired_key_ends_the_session(self, browser):
        account_id, _ = await self._second_admin_session(browser)
        get_auth_store().set_expiry(account_id, 1)
        assert (await browser.get(REST_ADMIN_CLIENTS_PATH)).status_code == 401

    async def test_deleted_account_loses_its_session(self, browser):
        account_id, _ = await self._second_admin_session(browser)
        get_auth_store().delete_account(account_id)
        assert (await browser.get(REST_ADMIN_CLIENTS_PATH)).status_code == 401


class TestLogout:
    async def test_logout_ends_the_session_and_clears_the_cookie(self, browser, test_token):
        login = await _login(browser, test_token)
        response = await browser.delete(
            REST_ADMIN_SESSION_PATH, headers={HEADER_ADMIN_CSRF: str(login["csrf_token"])}
        )
        assert response.status_code == 204
        assert "max-age=0" in response.headers["set-cookie"].lower()
        assert len(admin_sessions._sessions) == 0
        assert (await browser.get(REST_ADMIN_SESSION_PATH)).status_code == 401

    async def test_logout_needs_the_csrf_token(self, browser, test_token):
        await _login(browser, test_token)
        response = await browser.delete(REST_ADMIN_SESSION_PATH)
        assert response.status_code == 403
        assert (await browser.get(REST_ADMIN_SESSION_PATH)).status_code == 200

    async def test_logout_of_an_ended_session_still_clears_the_cookie(self, browser, test_token):
        await _login(browser, test_token)
        admin_sessions.clear()  # the session ended on the server (restart, idle)
        response = await browser.delete(REST_ADMIN_SESSION_PATH)
        assert response.status_code == 204
        assert "max-age=0" in response.headers["set-cookie"].lower()

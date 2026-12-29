# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""``DELETE /api/v1/admin/clients/{client_id}`` when a cascade cannot finish."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from hsync_common.protocol.rest import REST_ADMIN_CLIENT_PATH
from httpx import ASGITransport, AsyncClient

from hsync_server.api import admin as admin_api
from hsync_server.auth_store import AuthStore
from tests.test_admin_history_api import _admin_app

CLIENT_ID = "acct-under-test"


@pytest.fixture
async def admin_client(test_headers) -> AsyncGenerator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=_admin_app()),
        base_url="http://test",
        headers=test_headers,
    ) as client:
        yield client


async def test_a_partial_cascade_is_a_delete_error_and_still_closes_sockets(
    admin_client, monkeypatch
):
    closed: list[str] = []

    def delete_account(self, account_id: str, *, cascade: bool = False) -> None:
        raise OSError("Account deleted, but the state of bucket(s) photos could not be removed.")

    monkeypatch.setattr(AuthStore, "delete_account", delete_account)
    monkeypatch.setattr(admin_api, "_close_ws_by_account", closed.append)

    response = await admin_client.delete(
        REST_ADMIN_CLIENT_PATH.format(client_id=CLIENT_ID), params={"cascade": "true"}
    )

    assert response.status_code == 500
    assert "photos" in response.text
    assert closed == [CLIENT_ID]


def test_closing_an_accounts_sockets_reaches_the_connection_manager(monkeypatch):
    """The helper the rotate/disable/delete endpoints call runs end to end."""
    from hsync_server.api.connection_manager import bucket_manager

    closed: list[str] = []
    monkeypatch.setattr(
        bucket_manager, "close_by_account", lambda account_id, **_: closed.append(account_id)
    )

    admin_api._close_ws_by_account(CLIENT_ID)

    assert closed == [CLIENT_ID]

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Account and bucket rules of the admin API, as the web console meets them.

Refusals carry a stable ``details.reason`` the console translates; the test
token belongs to the built-in admin, so "self" and "built-in" coincide here.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from hsync_common.protocol.rest import (
    REST_ADMIN_AUDIT_PATH,
    REST_ADMIN_BUCKETS_PATH,
    REST_ADMIN_CLIENT_EXPIRY_PATH,
    REST_ADMIN_CLIENT_PATH,
    REST_ADMIN_CLIENT_ROLE_PATH,
    REST_ADMIN_CLIENT_ROTATE_KEY_PATH,
    REST_ADMIN_CLIENTS_PATH,
    REST_ADMIN_OVERVIEW_PATH,
    REST_ADMIN_PRUNE_CONFLICTS_PATH,
    rest_bucket_base,
)
from httpx import ASGITransport, AsyncClient

from hsync_server import config
from hsync_server.auth_store import BUILTIN_ADMIN_ID, ConflictError, get_auth_store
from hsync_server.auth_store.credentials import parse_expiry
from hsync_server.main import app


@pytest.fixture
async def admin(test_headers) -> AsyncGenerator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test", headers=test_headers
    ) as client:
        yield client


def _reason(response) -> str | None:
    return response.json().get("details", {}).get("reason")


class TestSelfAndBuiltin:
    async def test_deleting_your_own_account_is_refused(self, admin):
        response = await admin.delete(REST_ADMIN_CLIENT_PATH.format(client_id=BUILTIN_ADMIN_ID))
        assert response.status_code == 409
        assert _reason(response) == "self_action"
        assert get_auth_store().get_account(BUILTIN_ADMIN_ID) is not None

    async def test_changing_your_own_role_is_refused(self, admin):
        response = await admin.patch(
            REST_ADMIN_CLIENT_ROLE_PATH.format(client_id=BUILTIN_ADMIN_ID), json={"role": "client"}
        )
        assert response.status_code == 409
        assert _reason(response) == "self_action"

    def test_the_builtin_admin_is_never_deleted_or_demoted(self):
        store = get_auth_store()
        store.create_account("second", "admin", None)
        for action in (
            lambda: store.delete_account(BUILTIN_ADMIN_ID),
            lambda: store.set_role(BUILTIN_ADMIN_ID, "client"),
        ):
            with pytest.raises(ConflictError) as raised:
                action()
            assert raised.value.reason == "builtin_admin"
        assert store.get_account(BUILTIN_ADMIN_ID).role == "admin"


class TestRole:
    async def test_promote_then_demote(self, admin):
        account_id, _ = get_auth_store().create_account("bob", "client", None)
        path = REST_ADMIN_CLIENT_ROLE_PATH.format(client_id=account_id)

        promoted = await admin.patch(path, json={"role": "admin"})
        assert promoted.status_code == 200
        assert promoted.json() == {"id": account_id, "role": "admin"}
        assert get_auth_store().get_account(account_id).role == "admin"

        demoted = await admin.patch(path, json={"role": "client"})
        assert demoted.status_code == 200
        assert get_auth_store().get_account(account_id).role == "client"

    async def test_a_role_change_closes_the_open_sockets(self, admin, monkeypatch):
        from hsync_server.api.connection_manager import bucket_manager

        closed: list[tuple[str, int]] = []
        monkeypatch.setattr(
            bucket_manager,
            "close_by_account",
            lambda account_id, *, code, reason: closed.append((account_id, code)),
        )
        account_id, _ = get_auth_store().create_account("bob", "client", None)

        await admin.patch(
            REST_ADMIN_CLIENT_ROLE_PATH.format(client_id=account_id), json={"role": "admin"}
        )

        assert closed == [(account_id, 1012)]

    async def test_an_unknown_role_or_account_is_refused(self, admin):
        bad = await admin.patch(
            REST_ADMIN_CLIENT_ROLE_PATH.format(client_id="nobody"), json={"role": "root"}
        )
        assert bad.status_code == 422
        missing = await admin.patch(
            REST_ADMIN_CLIENT_ROLE_PATH.format(client_id="nobody"), json={"role": "client"}
        )
        assert missing.status_code == 404
        assert _reason(missing) == "account_not_found"

    def test_demoting_the_last_usable_admin_is_refused(self):
        store = get_auth_store()
        other, _ = store.create_account("ops2", "admin", None)
        store.disable(BUILTIN_ADMIN_ID)
        with pytest.raises(ConflictError) as raised:
            store.set_role(other, "client")
        assert raised.value.reason == "last_admin"
        store.set_role(other, "client", force=True)
        assert store.get_account(other).role == "client"


class TestLastUsableAdmin:
    def test_an_admin_with_an_expired_key_does_not_count(self):
        store = get_auth_store()
        expired, _ = store.create_account("stale", "admin", None)
        store.set_expiry(expired, int(time.time()) - 60)
        with pytest.raises(ConflictError) as raised:
            store.disable(BUILTIN_ADMIN_ID)
        assert raised.value.reason == "last_admin"

    def test_a_live_admin_counts(self):
        store = get_auth_store()
        store.create_account("ops3", "admin", int(time.time()) + 3600)
        store.disable(BUILTIN_ADMIN_ID)
        assert store.get_account(BUILTIN_ADMIN_ID).status == "disabled"

    async def test_the_overview_counts_active_admins_only(self, admin):
        store = get_auth_store()
        disabled, _ = store.create_account("old-admin", "admin", None)
        store.disable(disabled)
        counts = (await admin.get(REST_ADMIN_OVERVIEW_PATH)).json()["accounts"]
        assert counts == {"total": 2, "active": 1, "admins": 1}


class TestExpiry:
    def test_a_past_expiry_is_refused(self):
        with pytest.raises(ValueError, match="future"):
            parse_expiry("2001-01-01T00:00:00+00:00", None)

    async def test_the_api_names_the_refusal(self, admin):
        account_id, _ = get_auth_store().create_account("eve", "client", None)
        response = await admin.post(
            REST_ADMIN_CLIENT_ROTATE_KEY_PATH.format(client_id=account_id),
            json={"expires_at": "2001-01-01T00:00:00Z"},
        )
        assert response.status_code == 400
        assert _reason(response) == "invalid_expiry"


class TestKeyLifetimeBounds:
    @pytest.mark.parametrize("days", [36_501, 10**12, 10**30])
    async def test_a_validity_past_a_century_is_refused(self, admin, days):
        response = await admin.post(
            REST_ADMIN_CLIENTS_PATH, json={"name": "laptop", "valid_days": days}
        )
        assert (response.status_code, _reason(response)) == (400, "invalid_expiry")
        assert get_auth_store().resolve_account("laptop") is None

    async def test_a_century_is_accepted(self, admin):
        response = await admin.post(
            REST_ADMIN_CLIENTS_PATH, json={"name": "laptop", "valid_days": 36_500}
        )
        assert response.status_code == 201

    async def test_an_endless_grace_is_refused_and_keeps_the_key(self, admin):
        account_id, _ = get_auth_store().create_account("laptop", "client", None)
        response = await admin.post(
            REST_ADMIN_CLIENT_ROTATE_KEY_PATH.format(client_id=account_id),
            json={"grace_seconds": 10**20},
        )
        assert (response.status_code, _reason(response)) == (400, "invalid_grace")
        assert get_auth_store().get_account(account_id).key_generation == 1


class TestReasons:
    async def test_a_conflict_names_its_reason_and_count(self, admin):
        owner, _ = get_auth_store().create_account("owner", "client", None)
        created = await admin.post(REST_ADMIN_BUCKETS_PATH, json={"bucket": "kept", "owner": owner})
        assert created.status_code == 201

        response = await admin.delete(REST_ADMIN_CLIENT_PATH.format(client_id=owner))
        assert response.status_code == 409
        assert response.json()["details"] == {"reason": "owns_buckets", "owned": 1}

        again = await admin.post(REST_ADMIN_BUCKETS_PATH, json={"bucket": "kept", "owner": owner})
        assert _reason(again) == "bucket_exists"
        taken = await admin.post(REST_ADMIN_CLIENTS_PATH, json={"name": "owner"})
        assert _reason(taken) == "name_taken"


class TestBucketDelete:
    async def test_a_ghost_bucket_is_deleted_through_the_api(self, admin):
        store = get_auth_store()
        store.set_owner_on_create("ghost", BUILTIN_ADMIN_ID)
        assert not (Path(config.get_buckets_path()) / "ghost").exists()

        response = await admin.delete(rest_bucket_base("ghost"))

        assert response.status_code == 200
        assert store.get_members("ghost") == []

    async def test_an_unknown_bucket_is_not_found(self, admin):
        response = await admin.delete(rest_bucket_base("nowhere"))
        assert response.status_code == 404


class TestAuditDetail:
    async def _newest(self, admin) -> dict:
        return (await admin.get(REST_ADMIN_AUDIT_PATH)).json()["entries"][0]

    async def test_a_preview_and_a_deletion_are_told_apart(self, admin):
        (Path(config.get_buckets_path()) / "photos").mkdir(parents=True, exist_ok=True)
        await admin.post(REST_ADMIN_PRUNE_CONFLICTS_PATH, json={"older_than_days": 30})
        assert (await self._newest(admin))["detail"] == "dry run bucket=* older_than_days=30.0"
        await admin.post(
            REST_ADMIN_PRUNE_CONFLICTS_PATH,
            json={"older_than_days": 30, "bucket": "photos", "dry_run": False},
        )
        assert (await self._newest(admin))["detail"] == "delete bucket=photos older_than_days=30.0"

    async def test_the_target_of_a_change_is_named_without_secrets(self, admin):
        await admin.post(REST_ADMIN_CLIENTS_PATH, json={"name": "zoe", "role": "client"})
        entry = await self._newest(admin)
        assert entry["detail"] == "name=zoe role=client"
        assert "hs_" not in str(entry)


class TestCreateRefusals:
    async def test_an_invalid_name_names_its_reason(self, admin):
        response = await admin.post(REST_ADMIN_CLIENTS_PATH, json={"name": "-bad"})
        assert response.status_code == 400
        assert _reason(response) == "invalid_name"

    async def test_an_unknown_role_is_refused_by_the_schema(self, admin):
        response = await admin.post(REST_ADMIN_CLIENTS_PATH, json={"name": "eve", "role": "root"})
        assert response.status_code == 422
        assert get_auth_store().resolve_account("eve") is None


class TestSetExpiryRefusals:
    async def test_an_empty_change_names_its_reason(self, admin):
        account_id, _ = get_auth_store().create_account("frank", "client", None)
        response = await admin.patch(
            REST_ADMIN_CLIENT_EXPIRY_PATH.format(client_id=account_id), json={}
        )
        assert response.status_code == 400
        assert _reason(response) == "invalid_expiry"

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alberto Basso

"""Member grant / owner transfer must not reveal an account's state.

Non-admins resolve only the immutable ``client_id`` (names are guessable); a
disabled target is reported exactly like an unknown one. These tests drive the
route coroutines with a stub store so the status/body contract is pinned
without a live server.
"""

from types import SimpleNamespace

import pytest
from starlette.requests import Request

from hsync_server.api import members
from hsync_server.api.members import (
    GrantMemberRequest,
    TransferOwnerRequest,
    _resolve_member_target,
    grant_member,
    transfer_or_reclaim_owner,
)
from hsync_server.auth import AuthContext
from hsync_server.exceptions import ValidationError


def _ctx(role: str = "owner") -> AuthContext:
    return AuthContext(id="caller", name="caller", role=role, key_generation=1)


def _target(status: str = "active") -> SimpleNamespace:
    return SimpleNamespace(id="target-id", name="target", status=status)


class _Store:
    def __init__(self) -> None:
        self.granted: list[tuple[str, str]] = []
        self.transferred: list[str] = []

    def get_account(self, account_id: str):
        return None

    def resolve_target(self, client_id, name):
        if (client_id is None) == (name is None):
            raise ValueError("Provide exactly one of client_id or name")
        return None

    def grant_member(self, bucket, target, caller, *, caller_is_admin):
        self.granted.append((bucket, target.id))
        return target.status == "active"

    def get_owner(self, bucket):
        return _target("active")

    def transfer_owner(self, bucket, target, caller, *, caller_is_admin):
        self.transferred.append(target.id)


def _request() -> Request:
    """A bare request: the handlers only note their audit detail on it."""
    return Request({"type": "http", "method": "POST", "headers": []})


@pytest.fixture
def store(monkeypatch) -> _Store:
    stub = _Store()
    monkeypatch.setattr(members, "get_auth_store", lambda: stub)
    monkeypatch.setattr(members, "_check_owner_or_admin", lambda *a, **k: None)
    return stub


class TestNameResolution:
    def test_a_non_admin_may_not_resolve_a_name(self, monkeypatch):
        def _no_lookup(*a, **k):  # pragma: no cover - must not run
            raise AssertionError("the name rule must refuse before any lookup")

        monkeypatch.setattr(members, "get_auth_store", _no_lookup)

        with pytest.raises(ValidationError):
            _resolve_member_target(GrantMemberRequest(name="alice"), caller_is_admin=False)

    def test_an_admin_may_resolve_a_name(self, monkeypatch):
        monkeypatch.setattr(members, "get_auth_store", lambda: _Store())

        # The stub has no accounts, but reaching the lookup proves the rule let
        # the request through (the result is the uniform not-found ``None``).
        assert (
            _resolve_member_target(GrantMemberRequest(name="alice"), caller_is_admin=True) is None
        )

    def test_both_selectors_still_hit_the_generic_validation(self, monkeypatch):
        monkeypatch.setattr(members, "get_auth_store", lambda: _Store())

        with pytest.raises(ValidationError):
            _resolve_member_target(
                GrantMemberRequest(client_id="c", name="n"), caller_is_admin=False
            )


class TestUniformResponses:
    @pytest.mark.anyio
    async def test_owner_transfer_unknown_and_disabled_are_identical(self, store):
        unknown = await transfer_or_reclaim_owner(
            _request(), "bucket", TransferOwnerRequest(client_id="missing"), _ctx()
        )
        store.get_account = lambda account_id: None
        monkeypatch_target = _target("disabled")

        original = members._resolve_member_target
        members._resolve_member_target = lambda req, *, caller_is_admin: monkeypatch_target
        try:
            disabled = await transfer_or_reclaim_owner(
                _request(), "bucket", TransferOwnerRequest(client_id="disabled-id"), _ctx()
            )
        finally:
            members._resolve_member_target = original

        assert unknown.status_code == disabled.status_code == 404
        assert unknown.body == disabled.body
        assert store.transferred == []

    @pytest.mark.anyio
    async def test_grant_unknown_and_disabled_are_identical(self, store):
        unknown = await grant_member(
            _request(), "bucket", GrantMemberRequest(client_id="missing"), _ctx()
        )

        original = members._resolve_member_target
        members._resolve_member_target = lambda req, *, caller_is_admin: _target("disabled")
        try:
            disabled = await grant_member(
                _request(), "bucket", GrantMemberRequest(client_id="disabled-id"), _ctx()
            )
        finally:
            members._resolve_member_target = original

        assert unknown.status_code == disabled.status_code == 201
        assert unknown.body == disabled.body
        assert store.granted == [("bucket", "target-id")]

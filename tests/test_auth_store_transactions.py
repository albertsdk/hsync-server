# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Regression tests: a failed auth-store write never leaves a transaction open.

The store shares one SQLite connection, so a write that fails after
``BEGIN IMMEDIATE`` without rolling back would make every later write fail with
"cannot start a transaction within a transaction". A trigger that aborts the
statement simulates a write failure the store does not translate.
"""

from __future__ import annotations

import sqlite3

import pytest

from hsync_server.auth_store import AuthStore


@pytest.fixture
def store(tmp_path) -> AuthStore:
    """A real auth store on a temporary database."""
    return AuthStore(str(tmp_path / "auth.db"))


@pytest.fixture
def failing_client_updates(store: AuthStore):
    """Make every UPDATE on ``clients`` abort, then restore the table."""
    store.conn.execute(
        "CREATE TEMP TRIGGER fail_client_update BEFORE UPDATE ON clients "
        "BEGIN SELECT RAISE(ABORT, 'simulated write failure'); END"
    )
    yield
    store.conn.execute("DROP TRIGGER IF EXISTS fail_client_update")


@pytest.mark.parametrize(
    "operation",
    [
        lambda s, account_id: s.rotate_key(account_id),
        lambda s, account_id: s.set_expiry(account_id, 0),
    ],
    ids=["rotate_key", "set_expiry"],
)
def test_a_failed_write_rolls_back_and_the_store_stays_writable(
    store: AuthStore, failing_client_updates, operation
):
    account_id, _token = store.create_account("alice", "client")

    with pytest.raises(sqlite3.IntegrityError, match="simulated write failure"):
        operation(store, account_id)

    assert not store.conn.in_transaction
    other_id, _token = store.create_account("bob", "client")
    assert store.get_account(other_id) is not None


class _ReadSpy:
    """Proxy over the store connection recording, per SELECT, whether a
    transaction was already open: a read-then-write is race-safe against the
    admin CLI (another process) only when both share one ``BEGIN IMMEDIATE``."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.reads_in_transaction: list[bool] = []

    def execute(self, sql: str, *args):
        if sql.lstrip().upper().startswith("SELECT"):
            self.reads_in_transaction.append(self._conn.in_transaction)
        return self._conn.execute(sql, *args)

    def __getattr__(self, name: str):
        return getattr(self._conn, name)


@pytest.fixture
def spy(store: AuthStore, monkeypatch) -> _ReadSpy:
    proxy = _ReadSpy(store.conn)
    monkeypatch.setattr(type(store), "conn", property(lambda _self: proxy))
    return proxy


def _owner_and_member(store: AuthStore):
    owner_id, _ = store.create_account("owner", "client")
    member_id, _ = store.create_account("member", "client")
    store.set_owner_on_create("photos", owner_id)
    member = store.get_account(member_id)
    assert member is not None
    return owner_id, member


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(lambda s, ids: s.rotate_key(ids[0], grace_seconds=60), id="rotate_key"),
        pytest.param(lambda s, ids: s.disable(ids[1].id), id="disable"),
        pytest.param(lambda s, ids: s.delete_account(ids[0], cascade=True), id="delete_account"),
        pytest.param(
            lambda s, ids: s.grant_member("photos", ids[1], ids[0], False), id="grant_member"
        ),
        pytest.param(
            lambda s, ids: (
                s.grant_member("photos", ids[1], ids[0], False),
                s.revoke_member("photos", ids[1].id, ids[0], False),
            ),
            id="revoke_member",
        ),
    ],
)
def test_reads_that_decide_a_write_run_inside_its_transaction(
    store: AuthStore, spy: _ReadSpy, operation, monkeypatch
):
    ids = _owner_and_member(store)
    monkeypatch.setattr(type(store), "_purge_bucket_state", staticmethod(lambda _bucket: None))
    spy.reads_in_transaction.clear()

    operation(store, ids)

    assert spy.reads_in_transaction
    assert all(spy.reads_in_transaction)


def test_set_expiry_on_a_missing_account_is_not_found(store: AuthStore):
    from hsync_server.auth_store import TargetNotFoundError

    with pytest.raises(TargetNotFoundError):
        store.set_expiry("missing-account", 0)


def test_grant_to_an_account_disabled_meanwhile_is_refused_uniformly(store: AuthStore):
    owner_id, member = _owner_and_member(store)
    # ``member`` was read while active; the CLI disables it before the grant.
    store.disable(member.id)

    assert store.grant_member("photos", member, owner_id, False) is False
    assert store.get_member_role("photos", member.id) is None

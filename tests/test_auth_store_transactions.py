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

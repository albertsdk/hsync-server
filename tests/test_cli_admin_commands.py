# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Characterization tests for the ``admin bucket`` membership commands.

The store-level invariants are covered in ``test_auth_store_membership.py``;
these pin the CLI wiring: target resolution, success output, and the exit-1
error path for every rejection.
"""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

import hsync_server.config as config
from hsync_server import __main__ as cli
from hsync_server.auth_store import BUILTIN_ADMIN_ID, AccountRow, get_auth_store

runner = CliRunner()
BUCKET = "photos"


def _create_bucket(name: str = BUCKET) -> None:
    result = runner.invoke(cli.app, ["admin", "bucket", "create", "--bucket", name])
    assert result.exit_code == 0, result.output


def _account(name: str) -> AccountRow:
    store = get_auth_store()
    account_id, _token = store.create_account(name)
    account = store.get_account(account_id)
    assert account is not None
    return account


def test_list_shows_owner_and_members() -> None:
    _create_bucket()
    member = _account("bob")
    get_auth_store().grant_member(BUCKET, member, BUILTIN_ADMIN_ID, True)

    result = runner.invoke(cli.app, ["admin", "bucket", "list"])

    assert result.exit_code == 0, result.output
    assert BUCKET in result.stdout
    assert "on-disk" in result.stdout
    assert "members=[bob]" in result.stdout


def test_grant_adds_a_member_and_prints_the_target() -> None:
    _create_bucket()
    bob = _account("bob").id

    result = runner.invoke(
        cli.app, ["admin", "bucket", "grant", "--bucket", BUCKET, "--client", "bob"]
    )

    assert result.exit_code == 0, result.output
    assert f"Granted: bob → member of {BUCKET}" in result.stdout
    assert get_auth_store().get_member_role(BUCKET, bob) == "member"


def test_grant_rejects_a_duplicate_member() -> None:
    _create_bucket()
    _account("bob")
    args = ["admin", "bucket", "grant", "--bucket", BUCKET, "--client", "bob"]
    runner.invoke(cli.app, args)

    result = runner.invoke(cli.app, args)

    assert result.exit_code == 1
    assert "Target is already a member." in (result.output + result.stderr)


def test_grant_rejects_an_unknown_client() -> None:
    _create_bucket()

    result = runner.invoke(
        cli.app, ["admin", "bucket", "grant", "--bucket", BUCKET, "--client", "ghost"]
    )

    assert result.exit_code == 1
    assert "account not found" in (result.output + result.stderr)


def test_revoke_removes_the_member() -> None:
    _create_bucket()
    bob = _account("bob").id
    runner.invoke(cli.app, ["admin", "bucket", "grant", "--bucket", BUCKET, "--client", "bob"])

    result = runner.invoke(
        cli.app, ["admin", "bucket", "revoke", "--bucket", BUCKET, "--client", "bob"]
    )

    assert result.exit_code == 0, result.output
    assert f"Revoked: bob from {BUCKET}" in result.stdout
    assert get_auth_store().get_member_role(BUCKET, bob) is None


def test_revoke_rejects_a_non_member() -> None:
    _create_bucket()
    _account("bob")

    result = runner.invoke(
        cli.app, ["admin", "bucket", "revoke", "--bucket", BUCKET, "--client", "bob"]
    )

    assert result.exit_code == 1
    assert "Account is not a member of this bucket." in (result.output + result.stderr)


def test_set_owner_transfers_and_demotes_the_previous_owner() -> None:
    _create_bucket()
    bob = _account("bob").id

    result = runner.invoke(
        cli.app, ["admin", "bucket", "set-owner", "--bucket", BUCKET, "--client", "bob"]
    )

    assert result.exit_code == 0, result.output
    assert f"Ownership transferred: {BUCKET} → bob" in result.stdout
    store = get_auth_store()
    assert store.get_owner(BUCKET).id == bob
    assert store.get_member_role(BUCKET, BUILTIN_ADMIN_ID) == "member"


def test_set_owner_reclaims_an_orphan() -> None:
    # Directory on disk with no membership rows: the CLI can reclaim it.
    (Path(config.get_buckets_path()) / BUCKET).mkdir()
    bob = _account("bob").id

    result = runner.invoke(
        cli.app, ["admin", "bucket", "set-owner", "--bucket", BUCKET, "--client", "bob"]
    )

    assert result.exit_code == 0, result.output
    assert f"Ownership reclaimed: {BUCKET} → bob" in result.stdout
    assert get_auth_store().get_owner(BUCKET).id == bob


def test_set_owner_rejects_a_missing_directory() -> None:
    _account("bob")

    result = runner.invoke(
        cli.app, ["admin", "bucket", "set-owner", "--bucket", "missing", "--client", "bob"]
    )

    assert result.exit_code == 1
    assert "bucket directory does not exist" in (result.output + result.stderr)


def test_set_owner_rejects_the_current_owner() -> None:
    _create_bucket()
    _account("bob")
    runner.invoke(cli.app, ["admin", "bucket", "set-owner", "--bucket", BUCKET, "--client", "bob"])

    result = runner.invoke(
        cli.app, ["admin", "bucket", "set-owner", "--bucket", BUCKET, "--client", "bob"]
    )

    assert result.exit_code == 1
    assert "Target is already the owner." in (result.output + result.stderr)

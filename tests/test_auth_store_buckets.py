# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Characterization tests for the bucket inventory mixin."""

from __future__ import annotations

from pathlib import Path

import pytest

from hsync_server.auth_store import AuthStore

BUCKET = "photos"


@pytest.fixture
def store(tmp_path) -> AuthStore:
    return AuthStore(str(tmp_path / "auth.db"))


@pytest.fixture
def buckets_root(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "buckets"
    root.mkdir()
    monkeypatch.setattr("hsync_server.config.get_buckets_path", lambda: str(root))
    return root


def _account(store: AuthStore, name: str):
    account_id, _token = store.create_account(name)
    account = store.get_account(account_id)
    assert account is not None
    return account


def test_inventory_merges_disk_membership_and_ghosts(store, buckets_root):
    owner = _account(store, "owner")
    member = _account(store, "member")
    store.set_owner_on_create(BUCKET, owner.id)
    store.grant_member(BUCKET, member, owner.id, False)
    # DB-only ghost: membership without a directory.
    store.set_owner_on_create("ghost", owner.id)

    (buckets_root / BUCKET).mkdir()
    (buckets_root / "orphan").mkdir()
    (buckets_root / ".hidden").mkdir()

    inventory = {item["name"]: item for item in store.list_all_buckets()}

    assert list(inventory) == ["ghost", "orphan", BUCKET]
    assert inventory[BUCKET] == {
        "name": BUCKET,
        "on_disk": True,
        "owner": {"id": owner.id, "name": "owner", "role": "owner"},
        "members": [{"id": member.id, "name": "member", "role": "member"}],
    }
    assert inventory["orphan"] == {"name": "orphan", "on_disk": True, "owner": None, "members": []}
    assert inventory["ghost"] == {
        "name": "ghost",
        "on_disk": False,
        "owner": {"id": owner.id, "name": "owner", "role": "owner"},
        "members": [],
    }
    assert ".hidden" not in inventory


def test_ghost_cleanup_removes_membership_rows_only(store, buckets_root):
    owner = _account(store, "owner")
    store.set_owner_on_create("ghost", owner.id)
    (buckets_root / BUCKET).mkdir()

    store.delete_bucket_db("ghost")

    assert store.get_members("ghost") == []
    assert [item["name"] for item in store.list_all_buckets()] == [BUCKET]


def test_full_delete_removes_the_directory(store, buckets_root):
    owner = _account(store, "owner")
    store.set_owner_on_create(BUCKET, owner.id)
    bucket_dir = buckets_root / BUCKET
    bucket_dir.mkdir()
    (bucket_dir / "payload.txt").write_text("kept elsewhere", encoding="utf-8")

    store.delete_bucket(BUCKET)

    assert not bucket_dir.exists()
    assert store.get_members(BUCKET) == []
    assert store.list_all_buckets() == []

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Characterization tests for the bucket inventory mixin."""

from __future__ import annotations

import shutil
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


def test_a_ghost_bucket_is_deleted_like_any_other(store, buckets_root):
    owner = _account(store, "owner")
    store.set_owner_on_create("ghost", owner.id)
    (buckets_root / BUCKET).mkdir()

    assert store.delete_bucket("ghost") is True

    assert store.get_members("ghost") == []
    assert [item["name"] for item in store.list_all_buckets()] == [BUCKET]


def test_deleting_an_unknown_bucket_reports_it(store, buckets_root):
    assert store.delete_bucket("nowhere") is False


def test_delete_drops_the_preserved_history(store, buckets_root):
    from hsync_server import history

    owner = _account(store, "owner")
    store.set_owner_on_create(BUCKET, owner.id)
    bucket_dir = buckets_root / BUCKET
    bucket_dir.mkdir()
    victim = bucket_dir / "kept.txt"
    victim.write_text("old bytes", encoding="utf-8")
    assert history.capture_file(BUCKET, str(victim), bucket_dir=str(bucket_dir), reason="delete")
    assert history.entries(BUCKET)

    store.delete_bucket(BUCKET)

    # A bucket re-created under the same name must not inherit the old versions.
    assert history.entries(BUCKET) == []
    assert BUCKET not in history.buckets()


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


def _seed_bucket_state(buckets_root: Path, bucket: str) -> str:
    """Record one version and one tombstone for *bucket*; return its folder id."""
    from hsync_server import tombstones, versions

    bucket_dir = buckets_root / bucket
    bucket_dir.mkdir(exist_ok=True)
    versions.record_version(bucket, str(bucket_dir), str(bucket_dir / "kept.txt"), "h" * 64)
    tombstones.record_deletion(bucket, str(bucket_dir), str(bucket_dir / "gone.txt"), "h" * 64)
    folder_id = versions.get_version_store(bucket).folder_id
    assert folder_id is not None
    return folder_id


def _assert_bucket_state_is_fresh(bucket: str, old_folder_id: str) -> None:
    from hsync_server import tombstones, versions

    assert len(versions.get_version_store(bucket)) == 0
    assert len(tombstones.get_tombstone_store(bucket)) == 0
    assert versions.get_version_store(bucket).folder_id != old_folder_id


def test_delete_drops_the_bucket_state_db(store, buckets_root):
    from hsync_server.config import get_state_db_path

    owner = _account(store, "owner")
    store.set_owner_on_create(BUCKET, owner.id)
    old = _seed_bucket_state(buckets_root, BUCKET)
    assert Path(get_state_db_path(BUCKET)).exists()

    store.delete_bucket(BUCKET)

    assert not Path(get_state_db_path(BUCKET)).exists()
    # A bucket re-created under the same name starts with no history.
    _assert_bucket_state_is_fresh(BUCKET, old)


def test_ghost_delete_also_drops_the_bucket_state(store, buckets_root):
    owner = _account(store, "owner")
    store.set_owner_on_create(BUCKET, owner.id)
    old = _seed_bucket_state(buckets_root, BUCKET)
    shutil.rmtree(buckets_root / BUCKET)

    store.delete_bucket(BUCKET)

    _assert_bucket_state_is_fresh(BUCKET, old)


def test_delete_on_a_shared_state_db_drops_only_that_bucket(
    store, buckets_root, tmp_path, monkeypatch
):
    from hsync_common.models.sqlstore import get_state_db

    from hsync_server import versions
    from hsync_server.config import get_state_db_path

    shared = tmp_path / "shared.db"
    monkeypatch.setenv("HSYNC_STATE_DB", str(shared))
    owner = _account(store, "owner")
    store.set_owner_on_create(BUCKET, owner.id)
    old = _seed_bucket_state(buckets_root, BUCKET)
    other = _seed_bucket_state(buckets_root, "other")
    db = get_state_db(get_state_db_path(BUCKET))
    db.conn.execute(
        "CREATE TABLE IF NOT EXISTS pending_rename (bucket TEXT PRIMARY KEY, src TEXT, dst TEXT, "
        "identity TEXT, cid TEXT, digest TEXT)"
    )
    db.conn.execute("INSERT INTO pending_rename VALUES (?, 'a', 'b', '1:1', 'c', NULL)", (BUCKET,))

    store.delete_bucket(BUCKET)

    assert shared.exists()
    assert db.conn.execute("SELECT COUNT(*) FROM pending_rename").fetchone()[0] == 0
    _assert_bucket_state_is_fresh(BUCKET, old)
    versions.evict_store("other")
    assert versions.get_version_store("other").folder_id == other
    assert len(versions.get_version_store("other")) == 1


def test_delete_clears_the_pending_rename_retry_flag(store, buckets_root):
    from hsync_server import rename_state

    owner = _account(store, "owner")
    store.set_owner_on_create(BUCKET, owner.id)
    _seed_bucket_state(buckets_root, BUCKET)
    rename_state._pending.add(BUCKET)
    try:
        store.delete_bucket(BUCKET)
        assert BUCKET not in rename_state._pending
    finally:
        rename_state._pending.discard(BUCKET)


def test_cascading_account_delete_drops_owned_bucket_state(store, buckets_root):
    owner = _account(store, "owner")
    store.set_owner_on_create(BUCKET, owner.id)
    old = _seed_bucket_state(buckets_root, BUCKET)

    victim = buckets_root / BUCKET / "kept.txt"
    victim.write_text("old bytes", encoding="utf-8")
    from hsync_server import history

    assert history.capture_file(
        BUCKET, str(victim), bucket_dir=str(buckets_root / BUCKET), reason="delete"
    )

    store.delete_account(owner.id, cascade=True)

    assert not (buckets_root / BUCKET).exists()
    _assert_bucket_state_is_fresh(BUCKET, old)
    assert history.entries(BUCKET) == []


def test_cascade_purges_every_owned_bucket_even_after_a_failure(store, buckets_root, monkeypatch):
    import hsync_server.bucket_state as bucket_state

    owner = _account(store, "owner")
    for bucket in ("alpha", "beta"):
        store.set_owner_on_create(bucket, owner.id)
        _seed_bucket_state(buckets_root, bucket)
    real_purge = bucket_state.purge_bucket_state

    def purge(bucket: str) -> None:
        if bucket == "alpha":
            raise OSError("disk says no")
        real_purge(bucket)

    monkeypatch.setattr(bucket_state, "purge_bucket_state", purge)

    with pytest.raises(OSError, match="alpha"):
        store.delete_account(owner.id, cascade=True)

    assert store.get_account(owner.id) is None
    assert (buckets_root / "alpha").exists()
    assert not (buckets_root / "beta").exists()


def test_a_shared_state_db_failure_is_a_delete_error(store, buckets_root, tmp_path, monkeypatch):
    import sqlite3

    from hsync_common.models.sqlstore import StateDb

    from hsync_server.bucket_provisioning import delete_bucket
    from hsync_server.exceptions import DeleteError

    monkeypatch.setenv("HSYNC_STATE_DB", str(tmp_path / "shared.db"))
    owner = _account(store, "owner")
    store.set_owner_on_create(BUCKET, owner.id)
    _seed_bucket_state(buckets_root, BUCKET)
    monkeypatch.setattr("hsync_server.bucket_provisioning.get_auth_store", lambda: store)
    monkeypatch.setattr(
        "hsync_server.bucket_provisioning.get_buckets_path", lambda: str(buckets_root)
    )

    def locked(self, bucket_name: str) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(StateDb, "forget_bucket", locked)

    with pytest.raises(DeleteError):
        delete_bucket(BUCKET)
    assert (buckets_root / BUCKET).exists()


def test_per_account_membership_lookup_uses_an_index(store):
    plan = store.conn.execute(
        "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM bucket_members "
        "WHERE client_id = ? AND role = 'owner'",
        ("x",),
    ).fetchall()
    assert any("idx_bucket_members_client" in row["detail"] for row in plan)

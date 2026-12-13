# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Characterization tests for the membership/ownership store mixin.

These pin the invariants the REST member routes rely on: one owner per bucket,
no self-grants, no silent owner revocation, admin-only orphan reclaim, and the
share-member set that excludes operator accounts.
"""

from __future__ import annotations

import pytest

from hsync_server.auth_store import AuthStore, ConflictError, TargetNotFoundError
from hsync_server.auth_store.models import AccountRow
from hsync_server.exceptions import ForbiddenError

BUCKET = "photos"


@pytest.fixture
def store(tmp_path) -> AuthStore:
    """A real auth store on a temporary database."""
    return AuthStore(str(tmp_path / "auth.db"))


def _account(store: AuthStore, name: str, role: str = "client") -> AccountRow:
    account_id, _token = store.create_account(name, role)
    account = store.get_account(account_id)
    assert account is not None
    return account


@pytest.fixture
def owner(store) -> AccountRow:
    account = _account(store, "owner")
    store.set_owner_on_create(BUCKET, account.id)
    return account


class TestMembershipReads:
    def test_owner_row_is_listed_with_its_role(self, store, owner):
        members = store.get_members(BUCKET)
        assert [(m.bucket, m.client_id, m.role) for m in members] == [(BUCKET, owner.id, "owner")]
        assert store.get_owner(BUCKET).id == owner.id
        assert store.get_member_role(BUCKET, owner.id) == "owner"
        assert store.count_owned_buckets(owner.id) == 1

    def test_access_is_owner_or_admin_only(self, store, owner):
        outsider = _account(store, "outsider")

        assert store.has_access(owner.id, BUCKET, is_admin=False) is True
        assert store.has_access(outsider.id, BUCKET, is_admin=False) is False
        assert store.has_access(outsider.id, BUCKET, is_admin=True) is True
        assert store.get_member_role(BUCKET, outsider.id) is None
        assert store.get_owner("missing") is None

    def test_share_members_exclude_operator_accounts(self, store, owner):
        member = _account(store, "member")
        admin = _account(store, "operator", role="admin")
        assert store.grant_member(BUCKET, member, owner.id, False) is True
        assert store.grant_member(BUCKET, admin, owner.id, False) is True

        assert store.get_share_member_ids(BUCKET) == {owner.id, member.id}


class TestGrantMember:
    def test_grant_adds_a_member(self, store, owner):
        target = _account(store, "target")

        assert store.grant_member(BUCKET, target, owner.id, False) is True
        assert store.get_member_role(BUCKET, target.id) == "member"

    def test_a_disabled_target_is_refused_without_revealing_it(self, store, owner):
        target = _account(store, "target")
        store.disable(target.id)
        disabled = store.get_account(target.id)

        assert store.grant_member(BUCKET, disabled, owner.id, False) is False
        assert store.get_member_role(BUCKET, target.id) is None

    def test_self_grant_and_duplicate_grant_are_conflicts(self, store, owner):
        target = _account(store, "target")

        with pytest.raises(ConflictError):
            store.grant_member(BUCKET, owner, owner.id, False)
        assert store.grant_member(BUCKET, target, owner.id, False) is True
        with pytest.raises(ConflictError):
            store.grant_member(BUCKET, target, owner.id, False)

    def test_the_owner_cannot_be_granted_as_member(self, store, owner):
        admin = _account(store, "operator", role="admin")

        with pytest.raises(ConflictError):
            store.grant_member(BUCKET, owner, admin.id, True)

    def test_a_non_owner_member_cannot_grant(self, store, owner):
        member = _account(store, "member")
        target = _account(store, "target")
        store.grant_member(BUCKET, member, owner.id, False)

        with pytest.raises(ForbiddenError):
            store.grant_member(BUCKET, target, member.id, False)

    def test_an_admin_can_grant_without_membership(self, store, owner):
        admin = _account(store, "operator", role="admin")
        target = _account(store, "target")

        assert store.grant_member(BUCKET, target, admin.id, True) is True


class TestRevokeMember:
    def test_a_member_is_revoked(self, store, owner):
        member = _account(store, "member")
        store.grant_member(BUCKET, member, owner.id, False)

        store.revoke_member(BUCKET, member.id, owner.id, False)

        assert store.get_member_role(BUCKET, member.id) is None

    def test_unknown_and_owner_targets_are_refused(self, store, owner):
        outsider = _account(store, "outsider")

        with pytest.raises(TargetNotFoundError):
            store.revoke_member(BUCKET, outsider.id, owner.id, False)
        with pytest.raises(ConflictError):
            store.revoke_member(BUCKET, owner.id, owner.id, False)

    def test_a_non_owner_member_cannot_revoke(self, store, owner):
        member = _account(store, "member")
        target = _account(store, "target")
        store.grant_member(BUCKET, member, owner.id, False)
        store.grant_member(BUCKET, target, owner.id, False)

        with pytest.raises(ForbiddenError):
            store.revoke_member(BUCKET, target.id, member.id, False)


class TestTransferOwner:
    def test_transfer_demotes_the_previous_owner(self, store, owner):
        target = _account(store, "target")
        store.grant_member(BUCKET, target, owner.id, False)

        store.transfer_owner(BUCKET, target, owner.id, False)

        assert store.get_owner(BUCKET).id == target.id
        assert store.get_member_role(BUCKET, owner.id) == "member"

    def test_invalid_targets_are_refused(self, store, owner):
        admin = _account(store, "operator", role="admin")
        target = _account(store, "target")

        store.transfer_owner(BUCKET, target, admin.id, True)
        with pytest.raises(ConflictError):
            store.transfer_owner(BUCKET, target, admin.id, True)

        store.disable(target.id)
        disabled = store.get_account(target.id)
        with pytest.raises(ConflictError):
            store.transfer_owner(BUCKET, disabled, admin.id, True)

    def test_a_non_owner_member_cannot_transfer(self, store, owner):
        member = _account(store, "member")
        target = _account(store, "target")
        store.grant_member(BUCKET, member, owner.id, False)
        store.grant_member(BUCKET, target, owner.id, False)

        with pytest.raises(ForbiddenError):
            store.transfer_owner(BUCKET, target, member.id, False)

    def test_an_admin_can_transfer_without_membership(self, store, owner):
        admin = _account(store, "operator", role="admin")
        target = _account(store, "target")

        store.transfer_owner(BUCKET, target, admin.id, True)

        assert store.get_owner(BUCKET).id == target.id


class TestReclaimOrphan:
    def test_only_an_admin_can_reclaim(self, store):
        target = _account(store, "target")

        with pytest.raises(ForbiddenError):
            store.reclaim_orphan(BUCKET, target, False)

        store.reclaim_orphan(BUCKET, target, True)
        assert store.get_owner(BUCKET).id == target.id

    def test_a_disabled_target_is_refused(self, store):
        target = _account(store, "target")
        store.disable(target.id)
        disabled = store.get_account(target.id)

        with pytest.raises(ConflictError):
            store.reclaim_orphan(BUCKET, disabled, True)

    def test_an_owned_bucket_is_not_an_orphan(self, store, owner):
        target = _account(store, "target")

        with pytest.raises(ConflictError):
            store.reclaim_orphan(BUCKET, target, True)

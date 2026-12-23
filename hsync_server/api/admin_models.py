# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Response models of the account, bucket, membership and history endpoints.

Each handler builds its body through one of these models and declares it as its
``response_model``, so the committed OpenAPI snapshot documents exactly the JSON
the server sends and the web console's types are generated from it.

Consumers: ``hsync_server.api.admin``, ``hsync_server.api.members``,
``hsync_server.api.buckets``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "AccountInfo",
    "AccountList",
    "AccountRole",
    "AccountRoleName",
    "AccountStatus",
    "AccountStatusName",
    "BucketDeleted",
    "BucketHistory",
    "BucketInventory",
    "BucketInventoryItem",
    "BucketMember",
    "CreatedAccount",
    "CreatedBucket",
    "DeletedAccount",
    "HistoryEntryInfo",
    "KeyExpiry",
    "MemberGranted",
    "MemberList",
    "MemberRevoked",
    "OwnerChanged",
    "RestoreResult",
    "RotatedKey",
]


# The values the auth store's CHECK constraints allow (``auth_store/db.py``).
AccountRoleName = Literal["admin", "client"]
AccountStatusName = Literal["active", "disabled"]


class AccountInfo(BaseModel):
    """An account as the API shows it: never its key hash or secret."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    role: AccountRoleName
    status: AccountStatusName
    key_prefix: str
    key_generation: int
    key_expires_at: int | None = Field(None, description="Key expiry (Unix UTC)")
    created_at: int
    last_used_at: int | None


class AccountList(BaseModel):
    clients: list[AccountInfo]


class CreatedAccount(BaseModel):
    id: str
    name: str
    role: AccountRoleName
    token: str = Field(..., description="Shown once: it cannot be recovered")
    info: str


class RotatedKey(BaseModel):
    token: str = Field(..., description="Shown once: it cannot be recovered")
    info: str


class KeyExpiry(BaseModel):
    id: str
    key_expires_at: int | None


class AccountStatus(BaseModel):
    id: str
    status: AccountStatusName


class AccountRole(BaseModel):
    id: str
    role: AccountRoleName


class DeletedAccount(BaseModel):
    id: str
    deleted: bool


class BucketMember(BaseModel):
    id: str
    name: str
    role: Literal["owner", "member"]


class BucketInventoryItem(BaseModel):
    name: str
    on_disk: bool = Field(..., description="False for a bucket known only by its memberships")
    owner: BucketMember | None = Field(None, description="Null for an orphan bucket")
    members: list[BucketMember]


class BucketInventory(BaseModel):
    buckets: list[BucketInventoryItem]


class CreatedBucket(BaseModel):
    bucket: str
    owner: str
    info: str


class BucketDeleted(BaseModel):
    info: str
    bucket: str


class HistoryEntryInfo(BaseModel):
    entry_id: str
    path: str
    size: int
    recorded_at: int
    reason: Literal["overwrite", "delete"]
    cid: str | None


class BucketHistory(BaseModel):
    bucket: str
    entries: list[HistoryEntryInfo] = Field(..., description="One page, newest first")
    total: int = Field(..., description="Entries matching the filter, every page included")
    next_cursor: str | None = Field(None, description="Pass as 'cursor' for the next page")
    storage_bytes: int = Field(..., description="Bytes the bucket's history holds, unfiltered")


class RestoreResult(BaseModel):
    status: Literal["restored", "unchanged"]
    path: str
    size: int


class MemberList(BaseModel):
    bucket: str
    members: list[BucketMember]


class MemberGranted(BaseModel):
    info: str
    bucket: str


class MemberRevoked(BaseModel):
    bucket: str
    client_id: str
    revoked: bool


class OwnerChanged(BaseModel):
    bucket: str
    owner: str
    name: str
    action: Literal["transferred", "reclaimed"]

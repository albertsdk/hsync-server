# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Shared authorization helper for bucket-scoped REST endpoints.

``check_bucket_access`` is the single source of truth for the imperative
"caller may access this bucket" check used by the file, tombstone, symlink,
delta and bucket-management endpoints. It raises:

- ``InvalidBucketNameError`` (400) when the bucket name is malformed.
- ``BucketNotFoundError`` (404) when the bucket directory does not exist
  **or** the authenticated account is neither admin nor a member — the two
  cases are deliberately indistinguishable so the endpoint never leaks the
  existence of a bucket the caller cannot access.

The check is intended to run as the first statement of an endpoint body,
before any request data is read or filesystem work is performed, so an
unauthorized caller is rejected with no side effects. The caller obtains
``ctx`` from the ``verify_api_key`` FastAPI dependency (already enforced
router-wide on ``auth_router``); this helper only enforces data-level
bucket authorization.
"""

from pathlib import Path

from hsync_common.ids import is_valid_cid

from hsync_server import rename_state
from hsync_server.api.connection_manager import bucket_manager
from hsync_server.api.paths import is_valid_bucket
from hsync_server.auth import AuthContext
from hsync_server.auth_store import get_auth_store
from hsync_server.bucket_provisioning import create_bucket
from hsync_server.config import get_buckets_path
from hsync_server.exceptions import (
    BucketNotFoundError,
    BucketProbeLimitedError,
    ConflictError,
    InvalidBucketNameError,
    ValidationError,
)
from hsync_server.rate_limiter import bucket_probe_limiter

__all__ = [
    "bucket_or_404",
    "bucket_path",
    "charge_unavailable_bucket",
    "check_bucket_access",
    "check_session_cid",
    "ensure_bucket_access",
    "has_bucket_access",
    "refuse_bucket_probe",
]


def bucket_path(bucket: str) -> Path:
    """Return a bucket's storage directory, rejecting a malformed name (400).

    No existence check: a caller that needs the 404 too uses :func:`bucket_or_404`.
    One definition for every bucket-scoped path build (the authz gate, the admin
    history endpoints and the permissions PATCH), so a malformed name is refused
    by the same rule wherever it is addressed.

    Consumers: ``hsync_server/api/authz.py``, ``hsync_server/api/admin.py``
    (bucket history) and ``hsync_server/api/files/permissions.py``.
    """
    if not is_valid_bucket(bucket):
        raise InvalidBucketNameError(details={"bucket": bucket})
    return Path(get_buckets_path()) / bucket


def bucket_or_404(bucket: str) -> Path:
    """Return the bucket directory, raising 400 (bad name) or 404 (absent).

    The shared prologue of every bucket-scoped check: a malformed name is a
    400 and a missing directory a 404, so the callers agree on the two
    rejections before applying their own authorization decision.
    """
    bucket_dir = bucket_path(bucket)
    if not bucket_dir.exists():
        raise BucketNotFoundError(details={"bucket": bucket})
    return bucket_dir


def has_bucket_access(bucket: str, ctx: AuthContext) -> bool:
    """Whether *ctx* is an admin or a member of *bucket* (no existence check)."""
    return get_auth_store().has_access(ctx.id, bucket, is_admin=(ctx.role == "admin"))


def refuse_bucket_probe(ctx: AuthContext) -> None:
    """Raise 429 when the account spent its budget of refused bucket names.

    Called before any self-service creation, so once the budget is spent a free
    name and a foreign one get the same answer.
    """
    if bucket_probe_limiter.exhausted(ctx.id):
        raise BucketProbeLimitedError(bucket_probe_limiter.retry_after(ctx.id))


def charge_unavailable_bucket(ctx: AuthContext) -> None:
    """Charge a name refused because another account holds it."""
    bucket_probe_limiter.charge(ctx.id)


def check_bucket_access(bucket: str, ctx: AuthContext) -> None:
    """Raise 404 if the caller cannot access *bucket* (or it doesn't exist).

    Returns ``None`` on success.  A nonexistent bucket and a bucket the
    caller has no membership on both map to ``BucketNotFoundError`` (404) so
    that existence is never leaked; a malformed name is a 400.
    """
    directory = bucket_or_404(bucket)
    store = get_auth_store()
    if not store.has_access(ctx.id, bucket, is_admin=(ctx.role == "admin")):
        # 404 to avoid leaking existence.
        raise BucketNotFoundError(details={"bucket": bucket})
    rename_state.retry_pending_rename(bucket, str(directory))


def check_session_cid(bucket: str, cid: str, ctx: AuthContext) -> None:
    """Raise unless the caller may sign a change to *bucket* with *cid*.

    The CID names the author in the version history and is the one session the
    resulting event skips, so another account's connected device must not be
    named: its owner would never hear of the change. Mirrors the WebSocket
    endpoint, which refuses a CID in use by another account.

    Raises:
        ValidationError: The CID is malformed (400).
        ConflictError: The CID belongs to another account's live session (409).
    """
    if not is_valid_cid(cid):
        raise ValidationError(message="Invalid client ID format", details={"cid": cid})
    manager = bucket_manager.buckets.get(bucket)
    session = manager.active_connections.get(cid) if manager else None
    if session is not None and session.account_id != ctx.id:
        raise ConflictError(message="Client ID in use by another account", details={"cid": cid})


def ensure_bucket_access(bucket: str, ctx: AuthContext) -> None:
    """Auto-create *bucket* if absent (caller becomes owner), then check access.

    Used by the upload endpoint, which creates the bucket directory on first
    upload. The ownership decision is delegated to
    ``hsync_server.bucket_provisioning.create_bucket`` — the single
    provisioning path shared with ``POST /buckets`` and the local admin CLI —
    so a request that loses a creation race can never roll back a directory it
    did not create: the loser gets ``ConflictError`` and falls through to the
    membership check (404 for a non-member, so existence is still not leaked).
    If the directory already exists and the caller may use it, this is
    equivalent to :func:`check_bucket_access`.

    Creating on first upload answers whether a name is free, so this path
    shares ``POST /buckets``'s budget of refused names: a foreign bucket is
    charged, and a spent budget refuses (429) everything but the caller's own
    buckets, a free name included.
    """
    exists = bucket_path(bucket).exists()
    if not (exists and has_bucket_access(bucket, ctx)):
        refuse_bucket_probe(ctx)
        if not exists:
            try:
                create_bucket(
                    bucket, owner_account_id=ctx.id, owner_name=ctx.name, enforce_quota=True
                )
            except ConflictError:
                # Another writer (a concurrent request, the admin CLI) created
                # it between the existence check and the creation.
                pass
        if not has_bucket_access(bucket, ctx):
            charge_unavailable_bucket(ctx)
    # Bucket exists — check access.
    check_bucket_access(bucket, ctx)

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Admin REST API for HSYNC Server.

All endpoints require ``role=admin``.  Operations:
- Account CRUD (create, list, rotate-key, set-expiry, set-role, disable, enable, delete).
- Bucket inventory (FS ∪ membership) and create-on-behalf.

Consumers: ``hsync_server.main`` (router inclusion).
"""

from __future__ import annotations

from asyncio import to_thread
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from hsync_common.protocol.rest import (
    REST_ADMIN_BUCKET_HISTORY_PATH,
    REST_ADMIN_BUCKET_HISTORY_RESTORE_PATH,
    REST_ADMIN_BUCKETS_PATH,
    REST_ADMIN_CLIENT_DISABLE_PATH,
    REST_ADMIN_CLIENT_ENABLE_PATH,
    REST_ADMIN_CLIENT_EXPIRY_PATH,
    REST_ADMIN_CLIENT_PATH,
    REST_ADMIN_CLIENT_ROLE_PATH,
    REST_ADMIN_CLIENT_ROTATE_KEY_PATH,
    REST_ADMIN_CLIENTS_PATH,
)
from loguru import logger as log
from pydantic import BaseModel, Field

from hsync_server import history
from hsync_server.api.admin_models import (
    AccountInfo,
    AccountList,
    AccountRole,
    AccountRoleName,
    AccountStatus,
    BucketHistory,
    BucketInventory,
    CreatedAccount,
    CreatedBucket,
    DeletedAccount,
    HistoryEntryInfo,
    KeyExpiry,
    RestoreResult,
    RotatedKey,
)
from hsync_server.api.authz import bucket_path
from hsync_server.api.paths import is_valid_bucket
from hsync_server.api.responses import (
    account_not_found_response,
    conflict_error_response,
    conflict_response,
    not_found_response,
)
from hsync_server.audit import note
from hsync_server.auth import AuthContext, require_admin
from hsync_server.auth_store import (
    AuthStore,
    ConflictError,
    TargetNotFoundError,
    check_grace,
    get_auth_store,
    parse_expiry,
    validate_name,
)
from hsync_server.bucket_provisioning import create_bucket
from hsync_server.exceptions import (
    DeleteError,
    FileOperationError,
    InvalidBucketNameError,
    ValidationError,
)
from hsync_server.maintenance import RestoreStatus, restore_entry
from hsync_server.rate_limiter import RATE_LIMIT_ADMIN, limiter

# Admin sub-router — all endpoints inherit auth_router's verify_api_key
# dependency, plus require_admin. Paths come from the shared REST SSOT.
admin_router = APIRouter(
    tags=["Admin"],
    dependencies=[Depends(require_admin)],
)

# Injected per request: the AuthStore singleton (reset/rebind-aware). One
# dependency instead of a ``store = get_auth_store()`` line in every handler.
StoreDep = Annotated[AuthStore, Depends(get_auth_store)]


# =============================================================================
# Request models
# =============================================================================


class CreateClientRequest(BaseModel):
    name: str = Field(..., description="Account name (1-64 chars, alphanumeric with . _ -)")
    role: AccountRoleName = Field(default="client", description="Account role")
    expires_at: str | None = Field(default=None, description="RFC3339 UTC expiry timestamp")
    valid_days: int | None = Field(default=None, ge=1, description="Key validity in days (≥1)")


class RotateKeyRequest(BaseModel):
    grace_seconds: int | None = Field(
        default=None, ge=1, description="Grace period for old key (≥1 second)"
    )
    expires_at: str | None = Field(default=None, description="RFC3339 UTC expiry for the new key")
    valid_days: int | None = Field(default=None, ge=1, description="Key validity in days (≥1)")


class SetExpiryRequest(BaseModel):
    expires_at: str | None = Field(default=None, description="RFC3339 UTC expiry timestamp")
    valid_days: int | None = Field(default=None, ge=1, description="Key validity in days (≥1)")
    none: bool = Field(default=False, description="Remove expiry")


class SetRoleRequest(BaseModel):
    role: AccountRoleName = Field(..., description="The account's new role")


class CreateBucketRequest(BaseModel):
    bucket: str = Field(..., description="Bucket name")
    owner: str = Field(..., description="Owner account id or name")


class RestoreHistoryRequest(BaseModel):
    overwrite: bool = Field(
        default=False,
        description="Replace a file already at that path (its bytes are preserved first)",
    )


# =============================================================================
# Helpers
# =============================================================================


def _parse_expiry(expires_at: str | None, valid_days: int | None) -> int | None:
    """Convert expires_at (RFC3339) or valid_days to Unix UTC, or None."""
    try:
        return parse_expiry(expires_at, valid_days)
    except ValueError as e:
        raise ValidationError(str(e), details={"reason": "invalid_expiry"}) from None


# =============================================================================
# Account endpoints
# =============================================================================


@admin_router.get(REST_ADMIN_CLIENTS_PATH, response_model=AccountList)
@limiter.limit(RATE_LIMIT_ADMIN)
async def list_clients(request: Request, store: StoreDep) -> JSONResponse:
    """List all accounts (never includes hashes or secrets)."""
    accounts = store.list_accounts()
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=AccountList(clients=[AccountInfo.model_validate(a) for a in accounts]).model_dump(),
    )


@admin_router.post(
    REST_ADMIN_CLIENTS_PATH, status_code=status.HTTP_201_CREATED, response_model=CreatedAccount
)
@limiter.limit(RATE_LIMIT_ADMIN)
async def create_client(
    request: Request, req: CreateClientRequest, store: StoreDep
) -> JSONResponse:
    """Create a new account. Returns the token once."""
    note(request, name=req.name, role=req.role)
    try:
        validate_name(req.name)
    except ValueError as e:
        raise ValidationError(str(e), details={"reason": "invalid_name"}) from None

    expires_at = _parse_expiry(req.expires_at, req.valid_days)

    try:
        account_id, token = await to_thread(store.create_account, req.name, req.role, expires_at)
    except ConflictError as e:
        return conflict_error_response(e)
    except ValueError as e:
        raise ValidationError(str(e)) from None

    log.info(f"Admin created account '{req.name}' (id={account_id}, role={req.role})")
    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=CreatedAccount(
            id=account_id,
            name=req.name,
            role=req.role,
            token=token,
            info="Save this token now: it cannot be recovered.",
        ).model_dump(),
    )


@admin_router.post(REST_ADMIN_CLIENT_ROTATE_KEY_PATH, response_model=RotatedKey)
@limiter.limit(RATE_LIMIT_ADMIN)
async def rotate_key(
    request: Request, client_id: str, req: RotateKeyRequest, store: StoreDep
) -> JSONResponse:
    """Rotate the account's key. Returns the new token once."""
    note(
        request,
        grace_seconds=req.grace_seconds,
        expires_at=req.expires_at,
        valid_days=req.valid_days,
    )
    expires_at = _parse_expiry(req.expires_at, req.valid_days)
    try:
        check_grace(req.grace_seconds)
    except ValueError as e:
        raise ValidationError(str(e), details={"reason": "invalid_grace"}) from None

    try:
        token = await to_thread(
            store.rotate_key, client_id, grace_seconds=req.grace_seconds, expires_at=expires_at
        )
    except TargetNotFoundError:
        return account_not_found_response()

    log.info(f"Rotated key for account {client_id}")
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=RotatedKey(
            token=token, info="Save this token now: it cannot be recovered."
        ).model_dump(),
    )


@admin_router.patch(REST_ADMIN_CLIENT_EXPIRY_PATH, response_model=KeyExpiry)
@limiter.limit(RATE_LIMIT_ADMIN)
async def set_expiry(
    request: Request, client_id: str, req: SetExpiryRequest, store: StoreDep
) -> JSONResponse:
    """Set, extend, or remove the key expiry."""
    note(
        request,
        *(["none"] if req.none else []),
        expires_at=req.expires_at,
        valid_days=req.valid_days,
    )
    if req.none:
        expires_at = None
    else:
        expires_at = _parse_expiry(req.expires_at, req.valid_days)
        if expires_at is None:
            raise ValidationError(
                "Provide 'expires_at', 'valid_days', or 'none'.",
                details={"reason": "invalid_expiry"},
            )

    try:
        await to_thread(store.set_expiry, client_id, expires_at)
    except TargetNotFoundError:
        return account_not_found_response()

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=KeyExpiry(id=client_id, key_expires_at=expires_at).model_dump(),
    )


@admin_router.post(REST_ADMIN_CLIENT_DISABLE_PATH, response_model=AccountStatus)
@limiter.limit(RATE_LIMIT_ADMIN)
async def disable_client(
    request: Request,
    client_id: str,
    ctx: Annotated[AuthContext, Depends(require_admin)],
    store: StoreDep,
) -> JSONResponse:
    """Disable an account (blocks auth, closes WS). Self-disable → 409."""
    if client_id == ctx.id:
        return conflict_response("Cannot disable your own account.", "self_action")
    try:
        await to_thread(store.disable, client_id)
    except TargetNotFoundError:
        return account_not_found_response()
    except ConflictError as e:
        return conflict_error_response(e)

    _close_ws_by_account(client_id)

    log.info(f"Disabled account {client_id}")
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=AccountStatus(id=client_id, status="disabled").model_dump(),
    )


@admin_router.post(REST_ADMIN_CLIENT_ENABLE_PATH, response_model=AccountStatus)
@limiter.limit(RATE_LIMIT_ADMIN)
async def enable_client(request: Request, client_id: str, store: StoreDep) -> JSONResponse:
    """Enable a previously disabled account."""
    try:
        await to_thread(store.enable, client_id)
    except TargetNotFoundError:
        return account_not_found_response()

    log.info(f"Enabled account {client_id}")
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=AccountStatus(id=client_id, status="active").model_dump(),
    )


@admin_router.patch(REST_ADMIN_CLIENT_ROLE_PATH, response_model=AccountRole)
@limiter.limit(RATE_LIMIT_ADMIN)
async def set_role(
    request: Request,
    client_id: str,
    req: SetRoleRequest,
    ctx: Annotated[AuthContext, Depends(require_admin)],
    store: StoreDep,
) -> JSONResponse:
    """Make an account an admin or a client. Changing your own role → 409."""
    note(request, role=req.role)
    if client_id == ctx.id:
        return conflict_response("Cannot change the role of your own account.", "self_action")
    try:
        await to_thread(store.set_role, client_id, req.role)
    except TargetNotFoundError:
        return account_not_found_response()
    except ConflictError as e:
        return conflict_error_response(e)

    # Open sessions carry the role they were admitted with: reconnect them.
    _close_ws_by_account(client_id, code=1012, reason="Account role changed")
    log.info(f"Set role of account {client_id} to {req.role}")
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=AccountRole(id=client_id, role=req.role).model_dump(),
    )


@admin_router.delete(REST_ADMIN_CLIENT_PATH, response_model=DeletedAccount)
@limiter.limit(RATE_LIMIT_ADMIN)
async def delete_client(
    request: Request,
    client_id: str,
    ctx: Annotated[AuthContext, Depends(require_admin)],
    store: StoreDep,
    cascade: bool = False,
) -> JSONResponse:
    """Delete an account. Use ?cascade=true to delete owned buckets. Self-delete → 409."""
    if client_id == ctx.id:
        return conflict_response("Cannot delete your own account.", "self_action")
    try:
        # A cascade waits on bucket locks and removes files: off the event loop.
        await to_thread(store.delete_account, client_id, cascade=cascade)
    except TargetNotFoundError:
        return account_not_found_response()
    except ConflictError as e:
        return conflict_error_response(e)
    except OSError as e:
        # The account row is gone: its sockets must close regardless.
        _close_ws_by_account(client_id)
        log.error(f"Account {client_id} deleted with cascade failures: {e}")
        raise DeleteError(
            message=str(e), details={"client_id": client_id, "reason": type(e).__name__}
        ) from None

    _close_ws_by_account(client_id)

    log.info(f"Deleted account {client_id}")
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=DeletedAccount(id=client_id, deleted=True).model_dump(),
    )


# =============================================================================
# Bucket inventory
# =============================================================================


@admin_router.get(REST_ADMIN_BUCKETS_PATH, response_model=BucketInventory)
@limiter.limit(RATE_LIMIT_ADMIN)
async def list_all_buckets(request: Request, store: StoreDep) -> JSONResponse:
    """List all buckets (FS ∪ membership), including orphans and ghosts."""
    # The inventory walks the buckets directory and runs a SQLite query; keep
    # that off the event loop like the other admin file-system work.
    buckets = await to_thread(store.list_all_buckets)
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=BucketInventory.model_validate({"buckets": buckets}).model_dump(),
    )


@admin_router.post(
    REST_ADMIN_BUCKETS_PATH, status_code=status.HTTP_201_CREATED, response_model=CreatedBucket
)
@limiter.limit(RATE_LIMIT_ADMIN)
async def create_bucket_on_behalf(
    request: Request, req: CreateBucketRequest, store: StoreDep
) -> JSONResponse:
    """Create a bucket on behalf of a specified owner (admin only)."""
    note(request, bucket=req.bucket, owner=req.owner)
    if not is_valid_bucket(req.bucket):
        raise InvalidBucketNameError(details={"bucket": req.bucket})

    # Resolve owner by id or name.
    target = await to_thread(store.resolve_account, req.owner)
    if target is None:
        return account_not_found_response()
    if target.status != "active":
        return conflict_response("Owner account is disabled.", "target_disabled")

    try:
        await to_thread(
            create_bucket, req.bucket, owner_account_id=target.id, owner_name=target.name
        )
    except ConflictError:
        return conflict_response("Bucket already exists.", "bucket_exists")

    log.info(f"Admin created bucket '{req.bucket}' on behalf of {target.name}")
    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=CreatedBucket(
            bucket=req.bucket, owner=target.id, info="Bucket created successfully."
        ).model_dump(),
    )


# =============================================================================
# Bucket history (ADR-0057)
# =============================================================================


def _history_cursor(item: history.HistoryItem) -> str:
    """An opaque position in the newest-first order: ``<recorded_at>:<entry_id>``."""
    return f"{item.entry['recorded_at']}:{item.entry_id}"


def _history_key(item: history.HistoryItem) -> tuple[int, str]:
    return item.entry["recorded_at"], item.entry_id


def _parse_history_cursor(cursor: str) -> tuple[int, str]:
    recorded_at, _, entry_id = cursor.partition(":")
    try:
        return int(recorded_at), entry_id
    except ValueError:
        raise ValidationError("Invalid history cursor.", details={"cursor": cursor}) from None


@admin_router.get(REST_ADMIN_BUCKET_HISTORY_PATH, response_model=BucketHistory)
@limiter.limit(RATE_LIMIT_ADMIN)
async def list_bucket_history(
    request: Request,
    bucket: str,
    limit: int = Query(100, ge=1, le=500),
    cursor: str | None = Query(None, description="'next_cursor' of the previous page"),
    q: str | None = Query(None, description="Only paths containing this text, case ignored"),
) -> JSONResponse:
    """List the versions the server preserved for one bucket, newest first, by page.

    The store, not the bucket directory, is the source of truth: a bucket whose
    directory went missing still answers with whatever it preserved (possibly
    nothing), as ``admin history list`` does. A cursor names a position, not an
    entry, so a page stays valid while entries are pruned. No absolute server
    path is ever exposed.
    """
    bucket_path(bucket)
    items = await to_thread(history.entries, bucket)
    storage = sum(item.entry["size"] for item in items)
    if q:
        needle = q.casefold()
        items = [item for item in items if needle in item.entry["relpath"].casefold()]
    total = len(items)
    if cursor is not None:
        position = _parse_history_cursor(cursor)
        items = [item for item in items if _history_key(item) < position]
    page = items[:limit]
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=BucketHistory(
            bucket=bucket,
            entries=[
                # ``reason`` is a plain string the record parser bounds: validate it.
                HistoryEntryInfo.model_validate(
                    {
                        "entry_id": item.entry_id,
                        "path": item.entry["relpath"],
                        "size": item.entry["size"],
                        "recorded_at": item.entry["recorded_at"],
                        "reason": item.entry["reason"],
                        "cid": item.entry["cid"],
                    }
                )
                for item in page
            ],
            total=total,
            next_cursor=_history_cursor(page[-1]) if len(items) > limit else None,
            storage_bytes=storage,
        ).model_dump(),
    )


@admin_router.post(REST_ADMIN_BUCKET_HISTORY_RESTORE_PATH, response_model=RestoreResult)
@limiter.limit(RATE_LIMIT_ADMIN)
async def restore_bucket_history_entry(
    request: Request,
    bucket: str,
    entry_id: str,
    req: RestoreHistoryRequest | None = None,
) -> JSONResponse:
    """Put a preserved version back at its path, as ``admin history restore`` does.

    The causal part is delegated to ``maintenance.restore_entry``: publishing the
    bytes, clearing the deletion marker and recording a new version must stay that
    single implementation, whatever the front-end.
    """
    directory = bucket_path(bucket)
    overwrite = req.overwrite if req is not None else False
    note(request, overwrite=overwrite)
    if not directory.is_dir():
        return not_found_response("Bucket not found.", "bucket_not_found")
    outcome = await to_thread(
        restore_entry,
        bucket,
        entry_id,
        bucket_dir=str(directory),
        overwrite=overwrite,
    )
    if outcome.status in (RestoreStatus.RESTORED, RestoreStatus.UNCHANGED):
        log.info(
            f"Admin restored history entry {entry_id} of bucket '{bucket}' ({outcome.status.value})"
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=RestoreResult(
                status="restored" if outcome.status is RestoreStatus.RESTORED else "unchanged",
                path=outcome.relpath,
                size=outcome.size,
            ).model_dump(),
        )
    if outcome.status is RestoreStatus.CONFLICT:
        return conflict_response(
            f"{outcome.relpath} is occupied; retry with overwrite=true to replace it.",
            "path_occupied",
        )
    if outcome.status is RestoreStatus.DAMAGED:
        return conflict_response(
            f"The preserved copy of {outcome.relpath} no longer matches its record.",
            "history_damaged",
        )
    if outcome.status is RestoreStatus.MISSING:
        return not_found_response(
            f"No usable history entry '{entry_id}'.", "history_entry_not_found"
        )
    raise FileOperationError(
        message=f"Could not restore {outcome.relpath}",
        details={"bucket": bucket, "entry_id": entry_id},
    )


# =============================================================================
# WS close helper
# =============================================================================


def _close_ws_by_account(
    account_id: str, *, code: int = 4003, reason: str = "Authentication revoked"
) -> None:
    """Close all WS connections for an account (best-effort)."""
    from hsync_server.api.connection_manager import bucket_manager

    bucket_manager.close_by_account(account_id, code=code, reason=reason)


log.info(f"Module {__name__} loaded")

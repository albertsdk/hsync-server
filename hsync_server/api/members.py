# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Membership and ownership API on the bucket path.

Endpoints (all require authentication):
- GET    /api/v1/buckets/{bucket}/members            — list members (owner/admin).
- POST   /api/v1/buckets/{bucket}/members            — grant member (owner/admin).
- DELETE /api/v1/buckets/{bucket}/members/{client_id} — revoke member (owner/admin).
- POST   /api/v1/buckets/{bucket}/owner               — transfer/reclaim (owner/admin).

Admin operates on any bucket; owner on their own; member gets 403; others 404.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import Depends, Request, status
from fastapi.responses import JSONResponse
from hsync_common.protocol.rest import (
    REST_MEMBERS_CLIENT_PATH_TEMPLATE,
    REST_MEMBERS_SUFFIX,
    REST_OWNER_SUFFIX,
    rest_bucket_template,
)
from loguru import logger as log
from pydantic import BaseModel, Field

from hsync_server.api.admin_models import (
    BucketMember,
    MemberGranted,
    MemberList,
    MemberRevoked,
    OwnerChanged,
)
from hsync_server.api.authz import bucket_or_404
from hsync_server.api.responses import (
    account_not_found_response,
    conflict_error_response,
    not_found_response,
)
from hsync_server.audit import note
from hsync_server.auth import AuthContext, verify_api_key
from hsync_server.auth_store import (
    AccountRow,
    ConflictError,
    ForbiddenError,
    TargetNotFoundError,
    get_auth_store,
)
from hsync_server.exceptions import (
    BucketNotFoundError,
    ValidationError,
)
from hsync_server.routers import auth_router


class GrantMemberRequest(BaseModel):
    client_id: str | None = Field(default=None, description="Target account id")
    name: str | None = Field(default=None, description="Target account name")


class TransferOwnerRequest(BaseModel):
    client_id: str | None = Field(default=None, description="Target account id")
    name: str | None = Field(default=None, description="Target account name")


def _check_owner_or_admin(bucket: str, ctx: AuthContext) -> None:
    """Raise 403 for members, 404 for non-members/nonexistent."""
    bucket_or_404(bucket)
    if ctx.role == "admin":
        return
    store = get_auth_store()
    role = store.get_member_role(bucket, ctx.id)
    if role == "owner":
        return
    if role == "member":
        raise ForbiddenError
    raise BucketNotFoundError(details={"bucket": bucket})


def _resolve_member_target(
    req: GrantMemberRequest | TransferOwnerRequest, *, caller_is_admin: bool
) -> AccountRow | None:
    """Resolve the request's single target account, or ``None`` when it is missing.

    Names are guessable, so a non-admin may only resolve an immutable
    ``client_id``; resolving a name is an administrator's mediated selection
    (the alternative is an account-enumeration oracle on an owner-accessible
    endpoint). The refusal happens before any lookup.

    The "exactly one of client_id/name" rule is owned by
    :meth:`AuthStore.resolve_target`; an invalid selector surfaces as a
    ``ValidationError`` and a missing account as ``None`` (the caller maps it to
    the uniform not-found response). Single point for the target-resolution
    prologue shared by ``grant_member`` and ``transfer_or_reclaim_owner``.
    """
    if req.name is not None and req.client_id is None and not caller_is_admin:
        raise ValidationError(
            "Grant members by client_id; only an administrator can resolve an account name."
        )
    try:
        return get_auth_store().resolve_target(req.client_id, req.name)
    except TargetNotFoundError:
        return None
    except ValueError as e:
        raise ValidationError(str(e)) from None


@auth_router.get(rest_bucket_template(REST_MEMBERS_SUFFIX), response_model=MemberList)
async def list_members(
    bucket: str,
    ctx: Annotated[AuthContext, Depends(verify_api_key)],
) -> JSONResponse:
    """List members of a bucket (owner/admin only; member gets 403)."""
    _check_owner_or_admin(bucket, ctx)

    store = get_auth_store()
    members = store.get_members(bucket)
    result = []
    for m in members:
        acct = store.get_account(m.client_id)
        # The store's role is a plain string its CHECK constraint bounds: validate it.
        result.append(
            BucketMember.model_validate(
                {"id": m.client_id, "name": acct.name if acct else "?", "role": m.role}
            )
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=MemberList(bucket=bucket, members=result).model_dump(),
    )


@auth_router.post(
    rest_bucket_template(REST_MEMBERS_SUFFIX),
    status_code=status.HTTP_201_CREATED,
    response_model=MemberGranted,
)
async def grant_member(
    request: Request,
    bucket: str,
    req: GrantMemberRequest,
    ctx: Annotated[AuthContext, Depends(verify_api_key)],
) -> JSONResponse:
    """Grant membership to an account (owner/admin only).

    The response is uniform whether or not the target account exists or is
    enabled; a missing or disabled account does not create a membership but
    returns the same 201 body, so the endpoint is not an account-state oracle.
    The owner can confirm the result via the member listing. A non-admin target
    must be an immutable ``client_id`` (see ``_resolve_member_target``).
    """
    note(request, client_id=req.client_id, name=req.name)
    _check_owner_or_admin(bucket, ctx)

    target = _resolve_member_target(req, caller_is_admin=(ctx.role == "admin"))
    if target is not None:
        store = get_auth_store()
        try:
            granted = store.grant_member(
                bucket, target, ctx.id, caller_is_admin=(ctx.role == "admin")
            )
        except ConflictError as e:
            return conflict_error_response(e)
        if granted:
            log.info(f"Granted membership on '{bucket}' to {target.name} (by {ctx.name})")

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=MemberGranted(info="Membership request accepted", bucket=bucket).model_dump(),
    )


@auth_router.delete(REST_MEMBERS_CLIENT_PATH_TEMPLATE, response_model=MemberRevoked)
async def revoke_member(
    bucket: str,
    client_id: str,
    ctx: Annotated[AuthContext, Depends(verify_api_key)],
) -> JSONResponse:
    """Revoke membership (owner/admin only; last owner must transfer first)."""
    _check_owner_or_admin(bucket, ctx)

    store = get_auth_store()
    try:
        store.revoke_member(bucket, client_id, ctx.id, caller_is_admin=(ctx.role == "admin"))
    except TargetNotFoundError:
        return not_found_response("Account is not a member of this bucket.", "not_a_member")
    except ConflictError as e:
        return conflict_error_response(e)

    # Close WS for that account on this bucket only.
    from hsync_server.api.connection_manager import bucket_manager

    bucket_manager.close_by_account_bucket(client_id, bucket)

    log.info(f"Revoked membership on '{bucket}' from {client_id} (by {ctx.name})")
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=MemberRevoked(bucket=bucket, client_id=client_id, revoked=True).model_dump(),
    )


@auth_router.post(rest_bucket_template(REST_OWNER_SUFFIX), response_model=OwnerChanged)
async def transfer_or_reclaim_owner(
    request: Request,
    bucket: str,
    req: TransferOwnerRequest,
    ctx: Annotated[AuthContext, Depends(verify_api_key)],
) -> JSONResponse:
    """Transfer ownership or reclaim an orphan bucket (owner/admin only).

    If the bucket has an owner, this transfers ownership (ex-owner stays
    member).  If the bucket has no owner (orphan), only admin can reclaim.
    """
    note(request, client_id=req.client_id, name=req.name)
    _check_owner_or_admin(bucket, ctx)

    target = _resolve_member_target(req, caller_is_admin=(ctx.role == "admin"))
    # A disabled account is ineligible for ownership; report it exactly like an
    # unknown one so the endpoint is not an account-state oracle.
    if target is None or target.status != "active":
        return account_not_found_response()

    store = get_auth_store()
    current_owner = store.get_owner(bucket)
    action: Literal["transferred", "reclaimed"]
    try:
        if current_owner is None:
            # Orphan reclaim — admin only (checked by _check_owner_or_admin
            # which allows admin; owner-of-nothing can't reach here).
            if ctx.role != "admin":
                raise ForbiddenError("Only admin can reclaim orphan buckets.")
            store.reclaim_orphan(bucket, target, caller_is_admin=True)
            action = "reclaimed"
        else:
            store.transfer_owner(bucket, target, ctx.id, caller_is_admin=(ctx.role == "admin"))
            action = "transferred"
    except ConflictError as e:
        return conflict_error_response(e)

    log.info(f"Ownership of '{bucket}' {action} to {target.name} (by {ctx.name})")
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=OwnerChanged(
            bucket=bucket, owner=target.id, name=target.name, action=action
        ).model_dump(),
    )


log.info(f"Module {__name__} loaded")

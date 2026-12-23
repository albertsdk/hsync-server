# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Web admin console session endpoints (ADR-0067).

``POST`` exchanges an admin token for a session cookie, ``GET`` describes the
current session (so a reloaded page recovers its CSRF token) and ``DELETE`` logs
out. The routes live on the public router: the login carries the token in its
body, and the other two authenticate the cookie with ``verify_session``; a
logout of a session that already ended only clears the cookie.

Consumers: ``hsync_server.main`` (router inclusion when the console is enabled).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from hsync_common.protocol.rest import ADMIN_SESSION_COOKIE, REST_ADMIN_SESSION_PATH
from loguru import logger as log
from pydantic import BaseModel, Field

from hsync_server.admin_sessions import (
    SESSION_ABSOLUTE_SECONDS,
    SESSION_IDLE_SECONDS,
    AdminSession,
    admin_sessions,
)
from hsync_server.auth import (
    AuthContext,
    console_network_allowed,
    verify_session,
    verify_token,
)
from hsync_server.auth_store import get_auth_store
from hsync_server.exceptions import ForbiddenError
from hsync_server.rate_limiter import (
    RATE_LIMIT_ADMIN,
    get_client_ip,
    get_request_address,
    limiter,
)

session_router = APIRouter(tags=["Admin console"])


class CreateSessionRequest(BaseModel):
    token: str = Field(..., min_length=1, description="An admin account token")


class SessionInfo(BaseModel):
    account_id: str
    account_name: str
    csrf_token: str = Field(..., description="Echo it in X-HSYNC-CSRF on unsafe requests")
    expires_at: int = Field(..., description="Absolute end of the session (Unix UTC)")
    idle_timeout_seconds: int


def _session_info(ctx: AuthContext, session: AdminSession) -> SessionInfo:
    return SessionInfo(
        account_id=ctx.id,
        account_name=ctx.name,
        csrf_token=session.csrf_token,
        expires_at=int(session.expires_at),
        idle_timeout_seconds=SESSION_IDLE_SECONDS,
    )


@session_router.post(REST_ADMIN_SESSION_PATH, status_code=status.HTTP_201_CREATED)
@limiter.limit(RATE_LIMIT_ADMIN)
async def create_session(
    request: Request, response: Response, req: CreateSessionRequest
) -> SessionInfo:
    """Log in to the console: verify an admin token and set the session cookie."""
    address = get_request_address(request)
    # Before the token is verified, so a refused network learns nothing about it.
    if not console_network_allowed(address):
        log.warning(f"[SECURITY] Console login refused from {address}")
        raise ForbiddenError
    store = get_auth_store()
    ctx = verify_token(req.token, store, client_key=get_client_ip(request))
    # The audit trail attributes the login, granted or refused, to the account.
    request.state.auth = ctx
    if ctx.role != "admin":
        log.warning(f"[SECURITY] Console login refused for non-admin account {ctx.name}")
        raise ForbiddenError
    # A prior key is valid only for its rotation grace window, which a session
    # would outlive: the console logs in with the active key only.
    if ctx.key_kind != "active":
        log.warning(f"[SECURITY] Console login refused for {ctx.name}: rotated-out key")
        raise ForbiddenError
    session_id, session = admin_sessions.create(ctx.id, ctx.key_generation)
    store.touch_last_used(ctx.id)
    response.set_cookie(
        ADMIN_SESSION_COOKIE,
        session_id,
        max_age=SESSION_ABSOLUTE_SECONDS,
        path="/",
        secure=True,
        httponly=True,
        samesite="strict",
    )
    log.info(f"Console session opened for {ctx.name} from {address}")
    return _session_info(ctx, session)


@session_router.get(REST_ADMIN_SESSION_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def get_session(
    request: Request,
    response: Response,  # slowapi writes its rate-limit headers into it
    ctx: Annotated[AuthContext, Depends(verify_session)],
) -> SessionInfo:
    """Describe the current console session."""
    return _session_info(ctx, request.state.admin_session)


@session_router.delete(REST_ADMIN_SESSION_PATH, status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(RATE_LIMIT_ADMIN)
async def delete_session(request: Request, response: Response) -> None:
    """Log out: end the session and clear its cookie.

    Idempotent: a session that already ended still gets its cookie cleared. A
    live one must pass ``verify_session`` (network and CSRF), so another page
    cannot end it.
    """
    try:
        ctx: AuthContext | None = verify_session(request)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_401_UNAUTHORIZED:
            raise
        ctx = None
    if ctx is not None:
        admin_sessions.revoke(request.cookies[ADMIN_SESSION_COOKIE])
        log.info(f"Console session closed for {ctx.name}")
    response.delete_cookie(
        ADMIN_SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict"
    )

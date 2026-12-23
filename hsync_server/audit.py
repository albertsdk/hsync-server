# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Administrative audit trail (ADR-0067): who changed what, from where, and how it
ended.

:class:`AdminAuditMiddleware` records every state-changing request to the admin
API, including refused console logins, and every bucket or membership change made
with an admin identity. It reads the identity the auth dependencies leave on the
request state, so it sits outside routing and never authenticates anything
itself. Bodies are never recorded: a login body carries a token. A handler
names what its body asked with :func:`note` (a dry run or a deletion, the
settings changed, the target account), never a secret.

Consumers: ``hsync_server.main`` (middleware), ``hsync_server.api.admin_server``
(listing).
"""

from __future__ import annotations

import re
import sqlite3
import time

from hsync_common.protocol.rest import (
    REST_API_PREFIX,
    REST_BUCKET_PATH_TEMPLATE,
    REST_BUCKETS_PREFIX,
    REST_MEMBERS_CLIENT_PATH_TEMPLATE,
    REST_MEMBERS_SUFFIX,
    REST_OWNER_SUFFIX,
    rest_bucket_template,
)
from loguru import logger as log
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from hsync_server.auth_store import AuditRecord, get_auth_store
from hsync_server.rate_limiter import get_request_address

__all__ = ["AdminAuditMiddleware", "is_audited", "note"]

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_ADMIN_PREFIX = f"{REST_API_PREFIX}/admin/"


def _template_pattern(template: str) -> re.Pattern[str]:
    return re.compile(re.sub(r"\\\{[^}]*\\\}", "[^/]+", re.escape(template)))


# Bucket routes any account may call: audited only when an admin calls them.
_ADMIN_ACTED_ROUTES = tuple(
    _template_pattern(template)
    for template in (
        REST_BUCKETS_PREFIX,
        REST_BUCKET_PATH_TEMPLATE,
        rest_bucket_template(REST_MEMBERS_SUFFIX),
        REST_MEMBERS_CLIENT_PATH_TEMPLATE,
        rest_bucket_template(REST_OWNER_SUFFIX),
    )
)


def note(request: Request, *words: str, **fields: object) -> None:
    """Describe the request's body in its audit record: ``words`` then ``key=value``.

    ``None`` fields are left out. Never pass a secret: the detail is shown to
    every admin.
    """
    parts = [*words, *(f"{key}={value}" for key, value in fields.items() if value is not None)]
    request.state.audit_detail = " ".join(parts)


def is_audited(method: str, path: str, actor_role: str | None) -> bool:
    """True when a request belongs in the audit trail."""
    if method in _SAFE_METHODS:
        return False
    if path.startswith(_ADMIN_PREFIX):
        return True
    return actor_role == "admin" and any(p.fullmatch(path) for p in _ADMIN_ACTED_ROUTES)


class AdminAuditMiddleware:
    """Pure ASGI middleware: record audited requests once their answer is known."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in _SAFE_METHODS:
            await self.app(scope, receive, send)
            return
        # Created here so the dependencies downstream write into this very dict,
        # whatever copies of the scope the routing layers make.
        state = scope.setdefault("state", {})
        answered: list[int] = []

        async def capture(message: Message) -> None:
            if message["type"] == "http.response.start":
                answered.append(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            self._record(scope, state, answered[0] if answered else 500)

    @staticmethod
    def _record(scope: Scope, state: dict, status: int) -> None:
        auth = state.get("auth")
        path = scope["path"]
        if not is_audited(scope["method"], path, auth.role if auth else None):
            return
        query = scope.get("query_string", b"").decode("latin-1")
        via = None if auth is None else "session" if "admin_session" in state else "token"
        record = AuditRecord(
            at=int(time.time()),
            actor_id=auth.id if auth else None,
            actor_name=auth.name if auth else None,
            via=via,
            method=scope["method"],
            path=f"{path}?{query}" if query else path,
            detail=state.get("audit_detail"),
            status=status,
            address=get_request_address(Request(scope)),
        )
        try:
            get_auth_store().record_audit(record)
        except sqlite3.Error as exc:
            # The request already ran: losing its record must not turn it into a 500.
            log.error(f"[SECURITY] Could not record audit entry {record}: {exc}")

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Web admin console sessions (ADR-0067).

A session is what the console holds instead of the admin token: an opaque id in
an ``HttpOnly`` cookie, mapped here to the account it was opened for. Only the
SHA-256 of the id is kept, in memory: one process serves a state directory, so
no other process needs to read it, and a restart ends every session.

The registry decides only lifetime (idle and absolute) and capacity; whether the
account behind a session may still act is re-checked on every request by
``hsync_server.auth.verify_session``.

Consumers: ``hsync_server.auth`` (cookie verification) and
``hsync_server.api.admin_session`` (login, info, logout).
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

__all__ = [
    "SESSION_ABSOLUTE_SECONDS",
    "SESSION_IDLE_SECONDS",
    "SESSION_MAX_COUNT",
    "AdminSession",
    "AdminSessionStore",
    "admin_sessions",
]

SESSION_IDLE_SECONDS = 30 * 60
SESSION_ABSOLUTE_SECONDS = 12 * 60 * 60
# A handful of operators, each with a few browsers: the cap only bounds memory
# against a script that logs in in a loop with a valid token.
SESSION_MAX_COUNT = 64


@dataclass
class AdminSession:
    """One console session. ``csrf_token`` is echoed by unsafe requests."""

    account_id: str
    key_generation: int
    csrf_token: str
    created_at: float
    last_seen_at: float

    @property
    def expires_at(self) -> float:
        """The absolute end of the session, whatever its activity."""
        return self.created_at + SESSION_ABSOLUTE_SECONDS

    def is_live(self, now: float) -> bool:
        return now < self.expires_at and now < self.last_seen_at + SESSION_IDLE_SECONDS


def _digest(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


class AdminSessionStore:
    """Bounded, lock-guarded registry of console sessions keyed by id digest."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[str, AdminSession] = {}

    def create(self, account_id: str, key_generation: int) -> tuple[str, AdminSession]:
        """Open a session; return its id (to set in the cookie) and its record.

        At capacity, expired sessions go first, then the least recently used one.
        """
        session_id = secrets.token_urlsafe(32)
        now = self._clock()
        session = AdminSession(
            account_id=account_id,
            key_generation=key_generation,
            csrf_token=secrets.token_urlsafe(32),
            created_at=now,
            last_seen_at=now,
        )
        with self._lock:
            self._drop_expired(now)
            while len(self._sessions) >= SESSION_MAX_COUNT:
                oldest = min(self._sessions, key=lambda k: self._sessions[k].last_seen_at)
                del self._sessions[oldest]
            self._sessions[_digest(session_id)] = session
        return session_id, session

    def lookup(self, session_id: str, *, touch: bool = True) -> AdminSession | None:
        """The live session for *session_id*.

        With *touch* the request counts as the operator's activity and refreshes
        the idle deadline; a background request passes ``touch=False``.
        """
        now = self._clock()
        key = _digest(session_id)
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                return None
            if not session.is_live(now):
                del self._sessions[key]
                return None
            if touch:
                session.last_seen_at = now
            return session

    def revoke(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(_digest(session_id), None)

    def clear(self) -> None:
        """Drop every session (tests)."""
        with self._lock:
            self._sessions.clear()

    def _drop_expired(self, now: float) -> None:
        for key in [k for k, s in self._sessions.items() if not s.is_live(now)]:
            del self._sessions[key]


admin_sessions = AdminSessionStore()

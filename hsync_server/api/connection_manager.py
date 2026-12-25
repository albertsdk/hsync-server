# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
WebSocket connection management for HSYNC Server.

- ``ConnectionManager``: per-bucket connections keyed by session CID.
  Each entry also tracks the account id and ``key_generation`` for
  revocation/re-check.
- ``BucketConnectionManager``: per-bucket managers + global/per-IP slot caps.
- ``bucket_manager``: process-wide singleton.

The registry is in-memory. Revocations made outside the API (the admin CLI)
are picked up by re-checking the DB on every inbound frame, every ping, and
before every broadcast (see ``events.py``).

One serving process owns the state directory (``hsync_server.instance_lock``),
so presence counters (``BucketConnectionManager.presence_counts``) and
broadcasts always observe the complete registry.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

from fastapi import WebSocket
from hsync_common.models.event import Event
from loguru import logger as log

from hsync_server.auth import AuthContext, session_is_live
from hsync_server.auth_store import get_auth_store
from hsync_server.config import get_ws_max_connections, get_ws_max_connections_per_ip
from hsync_server.constants import ActionLabel

# Strong references to fire-and-forget close tasks: without this the event loop
# may garbage-collect a task before it runs (and the close would be lost).
_CLOSE_TASKS: set[asyncio.Task[None]] = set()

# A recipient that stops reading (full TCP send buffer) would otherwise block
# the whole fan-out at ``send_json``: the broadcast is awaited by the sender's
# message loop, so one stalled member could freeze every other member.
_WS_SEND_TIMEOUT_S = 5.0


def _release_close_task(task: asyncio.Task[None]) -> None:
    """Retain-cycle drop plus exception consumption for best-effort closes.

    ``task.exception()`` must be read: without it an unexpected failure in a
    close coroutine is reported by the loop as "Task exception was never
    retrieved". A broken peer is expected here, so the reason is debug-level.
    """
    _CLOSE_TASKS.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        log.debug(f"{ActionLabel.WS} Background socket close failed: {error!r}")


def fire_and_forget(coro: Coroutine[Any, Any, None]) -> None:
    """Schedule *coro* on the loop and retain it until it completes."""
    task = asyncio.ensure_future(coro)
    _CLOSE_TASKS.add(task)
    task.add_done_callback(_release_close_task)


async def close_quietly(websocket: WebSocket, code: int, reason: str) -> None:
    """Close a socket, tolerating an already-broken connection."""
    try:
        await websocket.close(code=code, reason=reason)
    except Exception as error:
        log.debug(f"{ActionLabel.WS} Socket close failed: {error!r}")


def describe_client(cid: str, device_name: str | None) -> str:
    """Return ``<cid>[, "<device name>"]``, the form session log lines use."""
    return f'{cid}, "{device_name}"' if device_name else cid


@dataclass
class ConnectionEntry:
    """A registered WebSocket connection with auth metadata."""

    websocket: WebSocket
    ctx: AuthContext
    bucket: str
    device_name: str
    address: str
    connected_at: float
    # Copies transfer sessions before their commit (``Capability.early_download``).
    reads_early: bool = False

    @property
    def account_id(self) -> str:
        """Account that owns the session."""
        return self.ctx.id

    @property
    def key_generation(self) -> int:
        """Key generation the session was accepted with."""
        return self.ctx.key_generation


class ConnectionManager:
    """Manages WebSocket connections for a single bucket.

    ``active_connections`` maps session CID → :class:`ConnectionEntry`.
    """

    def __init__(self) -> None:
        self.active_connections: dict[str, ConnectionEntry] = {}

    def describe(self, cid: str) -> str:
        """Return *cid* for a log line, with the device name while it is registered."""
        entry = self.active_connections.get(cid)
        return describe_client(cid, entry.device_name if entry else None)

    def disconnect(self, client_id: str, websocket: WebSocket | None = None) -> None:
        """Remove a client's WebSocket connection.

        When *websocket* is given, the registration is dropped only if it
        still belongs to that very socket.  Empty per-bucket managers are
        pruned to prevent unbounded memory growth.
        """
        entry = self.active_connections.get(client_id)
        if entry is None:
            return
        if websocket is None or entry.websocket is websocket:
            self.active_connections.pop(client_id, None)

    def _drop_if_current(self, cid: str, websocket: WebSocket) -> None:
        """Drop the registration for *cid* only if it still belongs to *websocket*.

        Guards the await points in :meth:`_send_to_all`: a reconnecting cid may
        have replaced the entry while we were awaiting, so the stale socket must
        never evict the newer one.
        """
        if (
            self.active_connections.get(cid) is not None
            and self.active_connections[cid].websocket is websocket
        ):
            self.active_connections.pop(cid, None)

    async def _send_to_all(
        self,
        payload: dict[str, Any],
        skip_cid: str | None = None,
        *,
        early_readers_only: bool = False,
    ) -> None:
        """Send *payload* to every connected client, re-checking authz per recipient.

        ``skip_cid`` excludes one sender (file events must not be echoed back
        to the connection that produced them; broadcast frames use ``None``).
        ``early_readers_only`` leaves out the devices without ``early_download``.
        Dead sockets and revoked accounts are dropped silently — the same
        re-checks ``send_message`` has always applied.
        """
        store = get_auth_store()
        for cid, entry in tuple(self.active_connections.items()):
            if skip_cid is not None and cid == skip_cid:
                continue
            if early_readers_only and not entry.reads_early:
                continue
            # Re-check recipient access before delivering: status, key expiry,
            # generation and (for a prior-key session) the grace deadline — a
            # rotated, revoked or grace-expired token must stop receiving even
            # before the socket is explicitly closed.
            account = store.get_account(entry.account_id)
            if account is None or not session_is_live(account, entry.ctx):
                self._drop_if_current(cid, entry.websocket)
                continue
            if not store.has_access(
                entry.account_id, entry.bucket, is_admin=(account.role == "admin")
            ):
                self._drop_if_current(cid, entry.websocket)
                continue
            try:
                await asyncio.wait_for(
                    entry.websocket.send_json(payload), timeout=_WS_SEND_TIMEOUT_S
                )
            except Exception as e:
                log.warning(
                    f"{ActionLabel.WS} Dropping dead/slow connection for "
                    f"{describe_client(cid, entry.device_name)}: {e}"
                )
                self._drop_if_current(cid, entry.websocket)
                fire_and_forget(close_quietly(entry.websocket, 1011, "Slow consumer"))

    async def send_message(self, event: Event) -> None:
        """Broadcast an event to all connected clients except the sender.

        Before delivering to each connection, the recipient's authz is
        re-checked (membership/status/generation) against the auth store.
        Dead sockets and revoked accounts are dropped silently.
        """
        await self._send_to_all(dict(event.to_dict()), skip_cid=event.cid)

    async def send_stream_frame(self, frame: dict[str, Any], origin_cid: str) -> None:
        """Send a session frame (ADR-0071) to the devices that read early."""
        await self._send_to_all(frame, skip_cid=origin_cid, early_readers_only=True)

    async def send_presence(self, payload: dict[str, Any]) -> None:
        """Broadcast a presence frame to every connected client.

        Uses the exact recipient re-checks of :meth:`send_message` but without
        the sender filter: presence is bucket-wide state, not a reply to one
        connection.
        """
        await self._send_to_all(payload)


class _SlotPool:
    """Global + per-client counters behind a pair of caps.

    The caps are read on every reservation (late binding), so tests and a
    reloaded configuration see the current values.
    """

    def __init__(self, label: str) -> None:
        self._label = label
        self._total = 0
        self._per_key: dict[str, int] = {}

    def try_acquire(self, key: str) -> bool:
        """Reserve one slot for *key*, or False when a cap is reached."""
        if self._total >= get_ws_max_connections():
            log.warning(f"WS global {self._label} limit reached ({self._total})")
            return False
        if self._per_key.get(key, 0) >= get_ws_max_connections_per_ip():
            log.warning(f"WS per-client {self._label} limit reached for {key}")
            return False
        self._total += 1
        self._per_key[key] = self._per_key.get(key, 0) + 1
        return True

    def release(self, key: str) -> None:
        """Return a slot reserved by :meth:`try_acquire`."""
        self._total = max(0, self._total - 1)
        remaining = self._per_key.get(key, 0) - 1
        if remaining > 0:
            self._per_key[key] = remaining
        else:
            self._per_key.pop(key, None)


class BucketConnectionManager:
    """Manages per-bucket ConnectionManager instances and slot accounting.

    Two independent pools share the configured caps: authenticated sessions,
    and handshakes still waiting for (or running) their token verification.
    The second bounds how many unauthenticated sockets one client network can
    hold open, which the session pool cannot do because it is charged only
    after authentication.
    """

    def __init__(self) -> None:
        self.buckets: dict[str, ConnectionManager] = {}
        self._sessions = _SlotPool("connection")
        self._handshakes = _SlotPool("pending handshake")

    def try_acquire_slot(self, client_ip: str) -> bool:
        """Reserve an authenticated connection slot (global and per-client caps)."""
        return self._sessions.try_acquire(client_ip)

    def release_slot(self, client_ip: str) -> None:
        """Release a previously reserved connection slot."""
        self._sessions.release(client_ip)

    def try_acquire_handshake(self, client_ip: str) -> bool:
        """Reserve a pre-authentication handshake slot (same caps as sessions)."""
        return self._handshakes.try_acquire(client_ip)

    def release_handshake(self, client_ip: str) -> None:
        """Release a handshake slot once authentication succeeded or failed."""
        self._handshakes.release(client_ip)

    def get_manager(self, bucket: str) -> ConnectionManager:
        """Get or create a ConnectionManager for a specific bucket."""
        manager = self.buckets.get(bucket)
        if manager is None:
            manager = ConnectionManager()
            self.buckets[bucket] = manager
            log.debug(f"Created ConnectionManager for bucket: {bucket}")
        return manager

    def presence_counts(self, bucket: str) -> tuple[int, int]:
        """Compute ``(connected, total)`` presence counters for *bucket*.

        ``total`` is the number of clients (accounts, non-admin) with bucket
        membership — the share as the central registry defines it. ``connected``
        is the number of those accounts with a live WebSocket.
        Admins are operators, not share members: they are excluded from both
        counters.
        """
        store = get_auth_store()
        member_ids = store.get_share_member_ids(bucket)
        manager = self.buckets.get(bucket)
        connected_ids = (
            {e.account_id for e in manager.active_connections.values()} if manager else set()
        )
        return len(connected_ids & member_ids), len(member_ids)

    def _prune_empty_managers(self) -> None:
        """Remove bucket managers with no active connections."""
        empty = [b for b, m in self.buckets.items() if not m.active_connections]
        for b in empty:
            self.buckets.pop(b, None)

    def _close_account_in_bucket(
        self,
        account_id: str,
        bucket: str,
        manager: ConnectionManager,
        *,
        code: int,
        reason: str,
    ) -> None:
        """Close every connection for *account_id* inside one bucket's manager."""
        for cid, entry in list(manager.active_connections.items()):
            if entry.account_id == account_id:
                fire_and_forget(close_quietly(entry.websocket, code, reason))
                manager.active_connections.pop(cid, None)
                log.info(
                    f"{ActionLabel.WS} Closed connection {describe_client(cid, entry.device_name)} "
                    f"(account {account_id}, bucket {bucket})"
                )

    # ------------------------------------------------------------------
    # Account-level close (rotate-key immediate / disable / delete)
    # ------------------------------------------------------------------

    def close_by_account(
        self, account_id: str, *, code: int = 4003, reason: str = "Authentication revoked"
    ) -> None:
        """Close all connections for *account_id* across all buckets."""
        for bucket, manager in list(self.buckets.items()):
            self._close_account_in_bucket(account_id, bucket, manager, code=code, reason=reason)
        self._prune_empty_managers()

    def close_by_account_bucket(
        self, account_id: str, bucket: str, *, code: int = 4009, reason: str = "Bucket not found"
    ) -> None:
        """Close connections for *account_id* on a specific *bucket* only."""
        manager = self.buckets.get(bucket)
        if manager is None:
            return
        self._close_account_in_bucket(account_id, bucket, manager, code=code, reason=reason)
        self._prune_empty_managers()

    # ------------------------------------------------------------------
    # Operator view (admin API)
    # ------------------------------------------------------------------

    def connections(self) -> list[tuple[str, ConnectionEntry]]:
        """Every live ``(cid, entry)``, a snapshot safe to iterate across awaits."""
        return [
            (cid, entry)
            for manager in list(self.buckets.values())
            for cid, entry in list(manager.active_connections.items())
        ]

    def close_connection(
        self,
        bucket: str,
        cid: str,
        *,
        code: int = 1012,
        reason: str = "Disconnected by an administrator",
    ) -> bool:
        """Close one connection; ``False`` when it is not registered.

        1012 (service restart) tells the client to reconnect: a disconnect
        resets a session, it does not revoke the account (disable it for that).
        """
        manager = self.buckets.get(bucket)
        entry = manager.active_connections.pop(cid, None) if manager else None
        if entry is None:
            return False
        fire_and_forget(close_quietly(entry.websocket, code, reason))
        log.info(
            f"{ActionLabel.WS} Closed connection {describe_client(cid, entry.device_name)} "
            f"(bucket {bucket}) by an administrator"
        )
        self._prune_empty_managers()
        return True


# Global singleton.
bucket_manager = BucketConnectionManager()

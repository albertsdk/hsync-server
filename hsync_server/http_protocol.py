# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
HTTP/1.1 protocol for the served socket: uvicorn's h11 protocol plus a header deadline.

uvicorn arms no timer on a fresh connection, and its keep-alive timer restarts
on every byte received. A client can therefore open connections and trickle a
request line and headers a byte at a time, holding each socket, and the file
descriptor behind it, for as long as it likes (slowloris). With built-in TLS
the server faces that client directly; behind a reverse proxy the proxy
usually bounds it, but nothing here relies on one.

:class:`HeaderDeadlineH11Protocol` gives every request an absolute deadline:
its request line and headers must be complete within
:data:`HEADER_DEADLINE_SECONDS` of the connection opening (after the TLS
handshake) or of the previous response ending. Trickling bytes does not extend
it. A request whose headers arrived is no longer timed here: a stalled body is
the request-body stall deadline's job (``HSYNC_BODY_STALL_TIMEOUT_SECONDS``,
``hsync_server.middleware.MaxRequestSizeMiddleware``), and a WebSocket upgrade
hands the socket to its own protocol.
"""

from __future__ import annotations

import asyncio

import h11
from uvicorn.protocols.http.h11_impl import H11Protocol

__all__ = ["HEADER_DEADLINE_SECONDS", "HeaderDeadlineH11Protocol"]

HEADER_DEADLINE_SECONDS = 30.0
"""Seconds a client has to send a request line and its headers.

Far above what any client needs (a request head is a few hundred bytes), far
below what a socket-holding scan needs to pin the server's descriptors.
"""


class HeaderDeadlineH11Protocol(H11Protocol):
    """uvicorn's h11 protocol, closing a connection whose request head is late."""

    header_deadline_s: float = HEADER_DEADLINE_SECONDS

    _header_deadline: asyncio.TimerHandle | None = None

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
        super().connection_made(transport)
        self._arm_header_deadline()

    def data_received(self, data: bytes) -> None:
        super().data_received(data)
        # h11 leaves the client in IDLE until the request line and every header
        # have arrived: past it, this request is no longer this timer's concern.
        if self.conn.their_state is not h11.IDLE:
            self._cancel_header_deadline()

    def on_response_complete(self) -> None:
        super().on_response_complete()
        # A kept-alive connection waits for its next request head: same deadline.
        if not self.transport.is_closing() and self.conn.their_state is h11.IDLE:
            self._arm_header_deadline()

    def connection_lost(self, exc: Exception | None) -> None:
        self._cancel_header_deadline()
        super().connection_lost(exc)

    def _arm_header_deadline(self) -> None:
        self._cancel_header_deadline()
        self._header_deadline = self.loop.call_later(self.header_deadline_s, self._header_late)

    def _cancel_header_deadline(self) -> None:
        if self._header_deadline is not None:
            self._header_deadline.cancel()
            self._header_deadline = None

    def _header_late(self) -> None:
        self._header_deadline = None
        if self.transport.is_closing() or self.conn.their_state is not h11.IDLE:
            return
        # No response: a client that cannot send a request head in time gets
        # nothing to parse either, and closing frees the descriptor at once.
        self.transport.close()

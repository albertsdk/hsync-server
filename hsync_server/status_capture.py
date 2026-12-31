# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""The status a request was answered with, for middleware that records it.

Consumers: ``hsync_server.activity``, ``hsync_server.audit``.
"""

from __future__ import annotations

from starlette.types import Message, Send

__all__ = ["StatusCapture"]


class StatusCapture:
    """An ASGI ``send`` that forwards every message and keeps the answer's status.

    ``status`` is 500 until the answer starts: a request that raises before
    that is answered with a 500 outside the middleware.
    """

    def __init__(self, send: Send) -> None:
        self._send = send
        self.status = 500

    async def __call__(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
        await self._send(message)

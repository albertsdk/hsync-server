# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Shared ``JSONResponse`` factories for the API error payloads.

The admin and membership endpoints return the same machine-readable error
envelopes (``{"error": "HSYNC-XXXX", "message": ...}``) with only the message
varying; these factories are the single definition so the codes cannot drift.

Consumers: ``hsync_server.api.admin``, ``hsync_server.api.members``.
"""

from __future__ import annotations

from fastapi import status
from fastapi.responses import JSONResponse

from hsync_server.exceptions import ConflictError

__all__ = [
    "account_not_found_response",
    "conflict_error_response",
    "conflict_response",
    "not_found_response",
]


def _payload(code: str, message: str, reason: str | None) -> dict:
    payload: dict = {"error": code, "message": message}
    if reason is not None:
        # A stable slug the web console translates; the message stays English.
        payload["details"] = {"reason": reason}
    return payload


def not_found_response(message: str, reason: str | None = None) -> JSONResponse:
    """404 payload carrying the HSYNC-2000 resource-not-found code."""
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content=_payload("HSYNC-2000", message, reason),
    )


def account_not_found_response() -> JSONResponse:
    """404 payload for an unknown account id or name."""
    return not_found_response("Account not found.", "account_not_found")


def conflict_response(message: str, reason: str | None = None) -> JSONResponse:
    """409 payload carrying the HSYNC-3004 conflict code."""
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content=_payload("HSYNC-3004", message, reason),
    )


def conflict_error_response(error: ConflictError) -> JSONResponse:
    """409 payload for a :class:`ConflictError`, its reason and details included."""
    content: dict = {"error": "HSYNC-3004", "message": str(error)}
    if error.details:
        content["details"] = error.details
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content=content)

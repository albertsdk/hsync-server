# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""HTTP response/request helpers shared by the file endpoints."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Request

from hsync_server.exceptions import ValidationError


def build_content_disposition(filename: str) -> str:
    """
    Build an RFC 6266 ``Content-Disposition`` value for a download *filename*.

    HTTP header values are encoded as latin-1, so a filename containing any
    character outside that repertoire (e.g. ``č``, ``ł``, CJK) cannot be placed
    verbatim in a quoted ``filename=`` parameter: doing so raises
    ``UnicodeEncodeError`` while the response headers are serialized and turns
    the download into a 500. Non-ASCII names are therefore emitted with the
    ``filename*=utf-8''<pct-encoded>`` form, which is exactly what Starlette's
    :class:`~starlette.responses.FileResponse` does for the identity branch —
    keeping both download branches consistent. Pure-ASCII names keep the plain
    quoted form.

    Args:
        filename: Filename to advertise (a bare basename, not a path).

    Returns:
        The header value, e.g. ``attachment; filename="report.txt"`` or
        ``attachment; filename*=utf-8''dati-%C4%8D``.
    """
    quoted = quote(filename)
    if quoted != filename:
        return f"attachment; filename*=utf-8''{quoted}"
    return f'attachment; filename="{filename}"'


async def read_request_body_capped(request: Request, max_bytes: int) -> bytes:
    """Read a request body without ever buffering more than *max_bytes*.

    Streams the body and raises as soon as the running total crosses the cap, so
    an oversized — or chunked, length-less — request is never fully
    materialised in memory first. A ``Content-Length`` over the cap is rejected
    before reading a single byte.

    Raises:
        ValidationError: When the declared or streamed body exceeds the cap.
    """
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            declared_size = int(declared)
        except ValueError:
            declared_size = None
        if declared_size is not None and declared_size > max_bytes:
            raise ValidationError(
                message="Request body too large",
                details={"max_size": max_bytes, "declared_size": declared_size},
            )

    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > max_bytes:
            raise ValidationError(
                message="Request body too large",
                details={"max_size": max_bytes, "received_size": len(body)},
            )
    return bytes(body)

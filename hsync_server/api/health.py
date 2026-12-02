# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Health check and time synchronization endpoints for HSYNC Server.

This module provides:
- A simple health check endpoint for monitoring and load balancer health probes.
- A time endpoint for clock synchronization between clients and server.
"""

import time

from fastapi.responses import JSONResponse, PlainTextResponse
from hsync_common.models.time import TimeSyncReply, WireReference, time_sync_reply_schema
from hsync_common.protocol.rest import REST_HEALTH_PATH, REST_TIME_PATH
from loguru import logger as log

from hsync_server.routers import public_router

# Hard cap on the /health probe payload: bounds the amplification surface of
# an unauthenticated endpoint that can return an arbitrary number of bytes.
# Kept at the client autotune default (256 KB) — the autotune probe is
# unauthenticated by design, so the cap is the mitigation.
HEALTH_MAX_PROBE_BYTES = 256 * 1024  # 256 KB

# The time response schema is published in the committed OpenAPI snapshot, but
# hsync-common owns the shape: the field list and the accepted ``reference``
# values are derived from the shared model, so the server never restates the
# contract (and the snapshot drift test pins the result).
_TIME_SYNC_REPLY_RESPONSE: dict[str, object] = {
    "description": "The server's clock anchor (shared time-authority body)",
    "content": {"application/json": {"schema": time_sync_reply_schema()}},
}


@public_router.get(
    REST_HEALTH_PATH,
    name="Monitoring - Health check endpoint",
    response_class=PlainTextResponse,
)
async def root(size: int = 0) -> str:
    """
    Health check endpoint.

    Returns an empty response with 200 OK status to indicate
    the server is healthy and accepting requests.

    When ``size`` is supplied, returns that many bytes (bounded to
    ``HEALTH_MAX_PROBE_BYTES``) so a client can measure throughput for
    auto-tuning. The payload is a deterministic NUL-byte string — never
    reflected request input.

    Returns:
        Empty string (200 OK response), or ``size`` NUL bytes.
    """
    if size:
        size = max(0, min(size, HEALTH_MAX_PROBE_BYTES))
        return "\0" * size
    return ""


@public_router.get(
    REST_TIME_PATH,
    name="Clock synchronization endpoint",
    responses={200: _TIME_SYNC_REPLY_RESPONSE},
)
async def get_time() -> JSONResponse:
    """Serve the server's clock anchor to every client.

    The sync server *is* the group's time reference, so it reports
    ``reference: server`` and no measurement of its own: ``uncertainty_s`` and
    ``age_s`` are null. Clients still compute the offset from their own
    round-trip (T1 before the request, T3 after it) and never from this value
    alone; the shared body is
    ``hsync_common.models.time.TimeSyncReply``, the same one the p2p master
    answers, so a client reads trust from one field in both modes.

    The endpoint is public: a client needs a reference before it holds a
    bucket-scoped credential.

    Consumers: ``hsync-client`` (``timesync.probe_authority_clock_offset``),
    ``hsync-android`` (``TimeSync`` / ``HsyncApi.getServerTime``).
    """
    return JSONResponse(
        TimeSyncReply(timestamp=time.time(), reference=WireReference.SERVER).to_wire()
    )


log.info(f"Module {__name__} loaded")

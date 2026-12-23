"""The served HTTP protocol closes a connection whose request head is late."""

import asyncio
import contextlib
import socket
import time

import pytest
import uvicorn

from hsync_server.http_protocol import HeaderDeadlineH11Protocol

DEADLINE_S = 0.5


class _ShortDeadline(HeaderDeadlineH11Protocol):
    header_deadline_s = DEADLINE_S


async def _app(scope, receive, send):
    if scope["type"] == "lifespan":
        while (await receive())["type"] != "lifespan.shutdown":
            await send({"type": "lifespan.startup.complete"})
        await send({"type": "lifespan.shutdown.complete"})
        return
    await send(
        {"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]}
    )
    await send({"type": "http.response.body", "body": b"ok"})


@contextlib.asynccontextmanager
async def _serving():
    """A real uvicorn server with the short deadline, on the test's own loop."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    config = uvicorn.Config(
        _app, host="127.0.0.1", port=port, http=_ShortDeadline, log_config=None, lifespan="on"
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield port
    finally:
        server.should_exit = True
        await task


async def _closed_after(reader: asyncio.StreamReader, limit_s: float) -> float | None:
    """Seconds until the server closes the stream, or None if still open at *limit_s*."""
    start = time.monotonic()
    try:
        data = await asyncio.wait_for(reader.read(), timeout=limit_s)
    except TimeoutError:
        return None
    assert data == b""  # closed without an answer
    return time.monotonic() - start


@pytest.mark.anyio
async def test_a_silent_connection_is_closed():
    async with _serving() as port:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        elapsed = await _closed_after(reader, limit_s=DEADLINE_S * 6)
        writer.close()

    assert elapsed is not None
    assert elapsed >= DEADLINE_S * 0.8


@pytest.mark.anyio
async def test_trickled_headers_do_not_extend_the_deadline():
    """Regression: every byte restarted uvicorn's timer, so the socket stayed open."""
    async with _serving() as port:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        head = b"GET / HTTP/1.1\r\nHost: x\r\nX-Slow: " + b"a" * 1000

        async def trickle():
            for byte in head:
                writer.write(bytes([byte]))
                await writer.drain()
                await asyncio.sleep(DEADLINE_S / 5)

        trickling = asyncio.create_task(trickle())
        elapsed = await _closed_after(reader, limit_s=DEADLINE_S * 6)
        trickling.cancel()
        writer.close()

    assert elapsed is not None


@pytest.mark.anyio
async def test_prompt_requests_are_served_and_an_idle_keep_alive_is_closed():
    async with _serving() as port:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        # Two prompt requests on one connection, the second after the first
        # head's deadline would have passed: each head has its own deadline.
        for pause in (DEADLINE_S * 0.6, DEADLINE_S * 0.6):
            await asyncio.sleep(pause)
            writer.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
            await writer.drain()
            status = await asyncio.wait_for(reader.readline(), timeout=2)
            assert status.startswith(b"HTTP/1.1 200")
            await asyncio.wait_for(reader.readuntil(b"ok"), timeout=2)
        # Then left idle, the kept-alive socket is closed.
        elapsed = await _closed_after(reader, limit_s=DEADLINE_S * 20)
        writer.close()

    assert elapsed is not None

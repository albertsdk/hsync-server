# HSYNC Server - HTTP-based file synchronization server
# Copyright (C) 2025 Alberto Basso
#
# Tests for middleware components.

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.testclient import TestClient

from hsync_server.constants import (
    HEADER_CLIENT_NAME,
    HEADER_PROTOCOL_VERSION,
    HEADER_SERVER_VERSION,
    HSYNC_VERSION,
    PROTOCOL_VERSION_REST,
)
from hsync_server.error_handlers import global_exception_handler
from hsync_server.logger import get_request_id
from hsync_server.middleware import (
    ApiSecurityHeadersMiddleware,
    DefaultRateLimitMiddleware,
    MaxRequestSizeMiddleware,
    PreAuthBodyMiddleware,
    RequestIdMiddleware,
    TransferAwareGZipMiddleware,
    VersionMiddleware,
)


@pytest.fixture
def app_with_middleware():
    """Create a FastAPI app with RequestIdMiddleware."""
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)

    @app.get("/test")
    async def test_endpoint():
        return {"request_id": get_request_id()}

    return app


@pytest.fixture
def client(app_with_middleware):
    """Create a test client for the app."""
    return TestClient(app_with_middleware)


class TestRequestIdMiddleware:
    """Tests for RequestIdMiddleware."""

    def test_generates_request_id_when_not_provided(self, client):
        """Test that a request ID is generated when not in headers."""
        response = client.get("/test")

        assert response.status_code == 200
        assert "X-Request-ID" in response.headers
        request_id = response.headers["X-Request-ID"]
        uuid.UUID(request_id)  # Raises if invalid

    def test_uses_existing_request_id_from_header(self, client):
        """Test that existing X-Request-ID header is preserved."""
        custom_id = "custom-request-id-12345"
        response = client.get("/test", headers={"X-Request-ID": custom_id})

        assert response.status_code == 200
        assert response.headers["X-Request-ID"] == custom_id

    def test_request_id_available_in_context(self, client):
        """Test that request ID is available in context during request."""
        custom_id = "context-test-id"
        response = client.get("/test", headers={"X-Request-ID": custom_id})

        assert response.status_code == 200
        data = response.json()
        assert data["request_id"] == custom_id

    def test_request_id_cleared_after_request(self, client):
        """Test that request ID is cleared from context after request."""
        client.get("/test", headers={"X-Request-ID": "temp-id"})

        # After request completes, context should be cleared
        assert get_request_id() is None

    def test_multiple_requests_have_different_ids(self, client):
        """Test that each request gets a unique ID."""
        response1 = client.get("/test")
        response2 = client.get("/test")

        id1 = response1.headers["X-Request-ID"]
        id2 = response2.headers["X-Request-ID"]

        assert id1 != id2

    def test_request_id_format_is_uuid(self, client):
        """Test that generated request ID is a valid UUID."""
        response = client.get("/test")

        request_id = response.headers["X-Request-ID"]
        # This will raise ValueError if not a valid UUID
        parsed = uuid.UUID(request_id)
        assert str(parsed) == request_id

    def test_markup_in_request_id_is_replaced(self, client):
        """A client value with loguru markup is not trusted nor reflected."""
        response = client.get("/test", headers={"X-Request-ID": "<red>spoof</red>"})

        request_id = response.headers["X-Request-ID"]
        assert request_id != "<red>spoof</red>"
        uuid.UUID(request_id)

    def test_overlong_request_id_is_replaced(self, client):
        """Overlong correlation ids are discarded."""
        response = client.get("/test", headers={"X-Request-ID": "a" * 200})

        request_id = response.headers["X-Request-ID"]
        assert request_id != "a" * 200
        uuid.UUID(request_id)


class TestRequestIdMiddlewareWithErrors:
    """Tests for RequestIdMiddleware error handling."""

    def test_request_id_cleared_on_exception(self):
        """Test that request ID is cleared even when exception occurs."""
        app = FastAPI()
        app.add_middleware(RequestIdMiddleware)

        @app.get("/error")
        async def error_endpoint():
            raise ValueError("Test error")

        client = TestClient(app, raise_server_exceptions=False)
        client.get("/error")

        # Context should still be cleared
        assert get_request_id() is None

    def test_response_has_request_id_on_error(self):
        """Test that response includes request ID even on 500 error."""
        app = FastAPI()
        app.add_middleware(RequestIdMiddleware)
        # Register the global exception handler so the X-Request-ID is
        # injected even when ServerErrorMiddleware bypasses the middleware.
        app.add_exception_handler(Exception, global_exception_handler)

        @app.get("/error")
        async def error_endpoint():
            raise ValueError("Test error")

        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/error", headers={"X-Request-ID": "error-test-id"})

        assert response.status_code == 500
        # The X-Request-ID must be present even on error responses
        assert "X-Request-ID" in response.headers
        assert response.headers["X-Request-ID"] == "error-test-id"


class TestRequestIdMiddlewareIntegration:
    """Integration tests for RequestIdMiddleware."""

    def test_works_with_multiple_endpoints(self):
        """Test middleware works across multiple endpoints."""
        app = FastAPI()
        app.add_middleware(RequestIdMiddleware)

        @app.get("/endpoint1")
        async def endpoint1():
            return {"id": get_request_id()}

        @app.get("/endpoint2")
        async def endpoint2():
            return {"id": get_request_id()}

        client = TestClient(app)

        resp1 = client.get("/endpoint1", headers={"X-Request-ID": "id1"})
        resp2 = client.get("/endpoint2", headers={"X-Request-ID": "id2"})

        assert resp1.json()["id"] == "id1"
        assert resp2.json()["id"] == "id2"


@pytest.fixture
def version_headers_enabled(monkeypatch: pytest.MonkeyPatch):
    """Force version-header disclosure on for one test.

    Patches the getter ``VersionMiddleware`` actually calls: the module-level
    import binds that function at import time, so a test that reloads
    ``hsync_server.config`` (``tests/test_config.py``) would otherwise leave the
    middleware reading a different, stale cache.
    """
    monkeypatch.setattr("hsync_server.middleware.get_expose_version_headers", lambda: True)


class TestVersionMiddleware:
    """Tests for VersionMiddleware.

    Version headers are off by default (``HSYNC_EXPOSE_VERSION_HEADERS``), so
    these tests pin both the default and the opt-in behaviour.
    """

    @staticmethod
    def _app() -> FastAPI:
        app = FastAPI()
        app.add_middleware(VersionMiddleware)

        @app.get("/test")
        async def test_endpoint():
            return {"status": "ok"}

        return app

    def test_version_headers_absent_by_default(self):
        """No build identifier reaches an unauthenticated caller."""
        response = TestClient(self._app()).get("/test")

        assert response.status_code == 200
        assert HEADER_SERVER_VERSION not in response.headers
        assert HEADER_PROTOCOL_VERSION not in response.headers

    def test_version_headers_advertised_when_enabled(self, version_headers_enabled):
        """The opt-in restores the informational headers."""
        response = TestClient(self._app()).get("/test")

        assert response.status_code == 200
        assert response.headers[HEADER_SERVER_VERSION] == HSYNC_VERSION
        assert response.headers[HEADER_PROTOCOL_VERSION] == PROTOCOL_VERSION_REST

    def test_accepts_matching_protocol(self):
        """A request with the server's protocol version is accepted."""
        response = TestClient(self._app()).get(
            "/test", headers={HEADER_PROTOCOL_VERSION: PROTOCOL_VERSION_REST}
        )

        assert response.status_code == 200

    def test_rejects_mismatched_protocol(self):
        """A mismatched protocol version is hard-failed with 426."""
        client = TestClient(self._app(), raise_server_exceptions=False)
        response = client.get("/test", headers={HEADER_PROTOCOL_VERSION: "api/999"})

        assert response.status_code == 426
        data = response.json()
        assert data["error"] == "Protocol version incompatible"
        # The caller's own value is echoed; the server's is not disclosed.
        assert data["client_protocol_version"] == "api/999"
        assert "server_protocol_version" not in data

    def test_426_does_not_advertise_version_headers(self):
        """Even a rejection carries no build identifier by default."""
        client = TestClient(self._app(), raise_server_exceptions=False)
        response = client.get("/test", headers={HEADER_PROTOCOL_VERSION: "api/999"})

        assert response.status_code == 426
        assert HEADER_SERVER_VERSION not in response.headers
        assert HEADER_PROTOCOL_VERSION not in response.headers

    def test_accepts_valid_client_name(self):
        """A request identifying a real product is accepted."""
        response = TestClient(self._app()).get(
            "/test", headers={HEADER_CLIENT_NAME: "hsync-client"}
        )

        assert response.status_code == 200

    def test_rejects_malformed_client_name(self):
        """A client name that looks like a module file is rejected with 400."""
        client = TestClient(self._app(), raise_server_exceptions=False)
        response = client.get("/test", headers={HEADER_CLIENT_NAME: "main_logic.py"})

        assert response.status_code == 400
        data = response.json()
        assert data["error"] == "Malformed client name"
        assert data["client_name"] == "main_logic.py"
        assert HEADER_SERVER_VERSION not in response.headers

    def test_rejects_ws_client_name_whitespace(self):
        """Whitespace or mixed-case product names are rejected."""
        client = TestClient(self._app(), raise_server_exceptions=False)
        for bad_name in ("HSYNC Client", "hsync_client"):
            response = client.get("/test", headers={HEADER_CLIENT_NAME: bad_name})
            assert response.status_code == 400, bad_name

    def test_missing_client_name_accepted(self):
        """Requests without the client name (health checks) keep working."""
        response = TestClient(self._app()).get("/test")

        assert response.status_code == 200

    def test_works_without_protocol_header(self):
        """Requests without the protocol header are accepted, unadvertised."""
        response = TestClient(self._app()).get("/test")

        assert response.status_code == 200
        assert HEADER_PROTOCOL_VERSION not in response.headers


class TestVersionMiddlewareIntegration:
    """Integration tests for VersionMiddleware with RequestIdMiddleware."""

    def test_both_middlewares_work_together(self):
        """Test that VersionMiddleware and RequestIdMiddleware work together."""
        app = FastAPI()
        app.add_middleware(RequestIdMiddleware)
        app.add_middleware(VersionMiddleware)

        @app.get("/test")
        async def test_endpoint():
            return {"request_id": get_request_id()}

        client = TestClient(app)
        response = client.get(
            "/test",
            headers={
                HEADER_PROTOCOL_VERSION: PROTOCOL_VERSION_REST,
                "X-Request-ID": "test-request-id",
            },
        )

        assert response.status_code == 200
        assert "X-Request-ID" in response.headers
        assert response.headers["X-Request-ID"] == "test-request-id"
        assert HEADER_SERVER_VERSION not in response.headers

    def test_enabled_headers_survive_the_middleware_chain(self, version_headers_enabled):
        """The opt-in still advertises the build next to the request ID."""
        app = FastAPI()
        app.add_middleware(RequestIdMiddleware)
        app.add_middleware(VersionMiddleware)

        @app.get("/test")
        async def test_endpoint():
            return {"request_id": get_request_id()}

        response = TestClient(app).get("/test")

        assert response.status_code == 200
        assert response.headers[HEADER_SERVER_VERSION] == HSYNC_VERSION

    def test_protocol_check_before_request_id(self):
        """A protocol mismatch returns 426 without setting a request ID."""
        app = FastAPI()
        app.add_middleware(RequestIdMiddleware)
        app.add_middleware(VersionMiddleware)

        @app.get("/test")
        async def test_endpoint():
            return {"request_id": get_request_id()}

        # An incompatible protocol must 426 before any request handling.
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get(
            "/test",
            headers={
                HEADER_PROTOCOL_VERSION: "api/999",
                "X-Request-ID": "should-not-appear",
            },
        )

        assert response.status_code == 426
        # Request ID should not be set since the protocol check failed early
        assert "X-Request-ID" not in response.headers


# =============================================================================
# TransferAwareGZipMiddleware
# =============================================================================

# Body served by the transfer routes in the tests below. Deliberately smaller
# than ``minimum_size``: Starlette's GZipMiddleware compresses the *first chunk*
# of a streamed response regardless of size, so a small transfer payload is the
# case that exposes the regression.
_TRANSFER_PAYLOAD = b"payload bytes that must arrive untouched\n"


def _gzip_app() -> FastAPI:
    """Build an app with the transfer-aware gzip middleware and its routes.

    Registers the two hsync endpoints that stream payload bytes (full-file
    download and delta literal download), a JSON listing above the gzip
    threshold, and a small JSON response, so one app exercises both sides of
    the boundary. The transfer routes stream their body, which is what the real
    endpoints do once an inner middleware has turned the ``FileResponse`` into a
    chunked stream — exactly the shape a plain ``GZipMiddleware`` compresses
    regardless of size.
    """

    async def _payload_stream():
        yield _TRANSFER_PAYLOAD

    app = FastAPI()
    app.add_middleware(TransferAwareGZipMiddleware, minimum_size=1000)

    @app.get("/api/v1/buckets/{bucket}/files/download")
    async def download_file():
        return StreamingResponse(_payload_stream())

    @app.get("/api/v1/buckets/{bucket}/files/delta/data/{token}")
    async def delta_data():
        return StreamingResponse(_payload_stream())

    @app.get("/api/v1/buckets/{bucket}/files/stream-reads/{read_id}/blocks")
    async def early_blocks():
        return StreamingResponse(_payload_stream())

    @app.get("/api/v1/buckets/{bucket}/files")
    async def list_files():
        return JSONResponse({"entries": [f"entry-{i:04d}" for i in range(200)]})

    @app.get("/small")
    async def small():
        return JSONResponse({"ok": True})

    return app


class TestTransferAwareGZipMiddleware:
    """Gzip applies to API metadata, never to hsync transfer payloads."""

    def test_download_path_is_not_gzipped(self):
        """An advertised-gzip download still arrives as identity bytes."""
        client = TestClient(_gzip_app())

        response = client.get(
            "/api/v1/buckets/b/files/download",
            params={"filename": "payload.txt"},
            headers={"Accept-Encoding": "gzip"},
        )

        assert response.status_code == 200
        assert "Content-Encoding" not in response.headers
        assert response.content == _TRANSFER_PAYLOAD

    def test_delta_data_path_is_not_gzipped(self):
        """The delta literal payload is a transfer payload too."""
        client = TestClient(_gzip_app())

        response = client.get(
            "/api/v1/buckets/b/files/delta/data/tok-123",
            headers={"Accept-Encoding": "gzip"},
        )

        assert response.status_code == 200
        assert "Content-Encoding" not in response.headers
        assert response.content == _TRANSFER_PAYLOAD

    def test_early_read_blocks_are_not_gzipped(self):
        """Blocks of a file still arriving are transfer payload as well."""
        response = TestClient(_gzip_app()).get(
            "/api/v1/buckets/b/files/stream-reads/0f/blocks", headers={"Accept-Encoding": "gzip"}
        )

        assert response.status_code == 200
        assert "Content-Encoding" not in response.headers
        assert response.content == _TRANSFER_PAYLOAD

    def test_api_listing_above_threshold_is_gzipped(self):
        """Metadata responses keep the size-based gzip behaviour."""
        client = TestClient(_gzip_app())

        response = client.get("/api/v1/buckets/b/files", headers={"Accept-Encoding": "gzip"})

        assert response.status_code == 200
        assert response.headers.get("Content-Encoding") == "gzip"
        assert len(response.json()["entries"]) == 200

    def test_compresses_at_zlib_default_level(self):
        """Level 9 (Starlette's default) costs ~1.7x the loop CPU for ~0.4% less."""
        middleware = TransferAwareGZipMiddleware(_gzip_app())

        assert middleware._gzip.compresslevel == 6

    def test_small_api_response_is_not_gzipped(self):
        """Responses below ``minimum_size`` stay uncompressed."""
        client = TestClient(_gzip_app())

        response = client.get("/small", headers={"Accept-Encoding": "gzip"})

        assert response.status_code == 200
        assert "Content-Encoding" not in response.headers


# =============================================================================
# MaxRequestSizeMiddleware
# =============================================================================


class TestMaxRequestSizeMiddleware:
    """Pre-auth request-body cap: declared-length fast path and chunked abort."""

    def test_declared_length_over_cap_is_413(self):
        app = FastAPI()
        app.add_middleware(MaxRequestSizeMiddleware, max_size=10)

        @app.post("/upload")
        async def _upload():
            return {"ok": True}

        response = TestClient(app).post("/upload", content=b"x" * 100)

        assert response.status_code == 413

    def test_body_under_cap_is_accepted(self):
        app = FastAPI()
        app.add_middleware(MaxRequestSizeMiddleware, max_size=1000)

        @app.post("/upload")
        async def _upload():
            return {"ok": True}

        response = TestClient(app).post("/upload", content=b"x" * 100)

        assert response.status_code == 200
        assert response.json() == {"ok": True}

    def test_zero_cap_disables_the_limit(self):
        app = FastAPI()
        app.add_middleware(MaxRequestSizeMiddleware, max_size=0)

        @app.post("/upload")
        async def _upload():
            return {"ok": True}

        response = TestClient(app).post("/upload", content=b"x" * (1024 * 1024))

        assert response.status_code == 200

    @pytest.mark.anyio
    async def test_chunked_body_without_length_is_aborted_early(self):
        """No Content-Length: the running total trips mid-stream."""
        consumed = 0

        async def app(scope, receive, send):
            nonlocal consumed
            while True:
                message = await receive()
                if message["type"] == "http.request":
                    consumed += len(message.get("body", b""))
                    if not message.get("more_body"):
                        break
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        middleware = MaxRequestSizeMiddleware(app, max_size=10)
        scope = {"type": "http", "method": "POST", "path": "/", "headers": []}
        chunks = iter(
            [
                {"type": "http.request", "body": b"x" * 8, "more_body": True},
                {"type": "http.request", "body": b"x" * 8, "more_body": True},
                {"type": "http.request", "body": b"x" * 8, "more_body": False},
            ]
        )

        async def receive():
            return next(chunks)

        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        await middleware(scope, receive, send)

        assert sent[0]["status"] == 413
        # Only the first chunk reached the app: the body was not drained.
        assert consumed == 8


class TestRequestBodyTiering:
    """Metadata bodies are held to the small cap; transfer bodies to the large one."""

    @staticmethod
    def _app() -> FastAPI:
        app = FastAPI()

        @app.post("/metadata")
        async def _metadata() -> dict[str, bool]:
            return {"ok": True}

        @app.post("/upload")
        async def _upload() -> dict[str, bool]:
            return {"ok": True}

        return app

    def test_json_body_over_the_metadata_cap_is_413(self):
        app = self._app()
        app.add_middleware(MaxRequestSizeMiddleware, max_size=10_000, metadata_max_size=64)

        response = TestClient(app).post(
            "/metadata",
            content=b"x" * 512,
            headers={"Content-Type": "application/json"},
        )

        assert response.status_code == 413

    def test_json_body_under_the_metadata_cap_is_accepted(self):
        app = self._app()
        app.add_middleware(MaxRequestSizeMiddleware, max_size=10_000, metadata_max_size=1024)

        response = TestClient(app).post(
            "/metadata",
            content=b"x" * 512,
            headers={"Content-Type": "application/json"},
        )

        assert response.status_code == 200

    def test_multipart_body_uses_the_large_cap(self):
        app = self._app()
        app.add_middleware(MaxRequestSizeMiddleware, max_size=10_000, metadata_max_size=64)

        response = TestClient(app).post(
            "/upload",
            content=b"x" * 512,
            headers={"Content-Type": "multipart/form-data; boundary=b"},
        )

        assert response.status_code == 200

    def test_multipart_body_over_the_large_cap_is_413(self):
        app = self._app()
        app.add_middleware(MaxRequestSizeMiddleware, max_size=128, metadata_max_size=64)

        response = TestClient(app).post(
            "/upload",
            content=b"x" * 512,
            headers={"Content-Type": "multipart/form-data; boundary=b"},
        )

        assert response.status_code == 413

    def test_a_large_json_route_keeps_the_large_cap(self):
        """The delta signature batch is JSON and legitimately far above 1 MiB."""
        app = FastAPI()

        @app.post("/api/v1/buckets/b/files/delta/signatures")
        async def _signatures() -> dict[str, bool]:
            return {"ok": True}

        app.add_middleware(
            MaxRequestSizeMiddleware,
            max_size=10_000,
            metadata_max_size=64,
            large_body_suffixes=("/files/delta/signatures",),
        )

        response = TestClient(app).post(
            "/api/v1/buckets/b/files/delta/signatures",
            content=b"x" * 4096,
            headers={"Content-Type": "application/json"},
        )

        assert response.status_code == 200


class TestInFlightBodyBudget:
    """Concurrent transfer bodies are budgeted process-wide and per client IP."""

    @staticmethod
    def _scope(peer: str = "10.0.0.1") -> dict:
        return {
            "type": "http",
            "method": "POST",
            "path": "/upload",
            "headers": [(b"content-type", b"multipart/form-data; boundary=b")],
            "client": (peer, 1234),
        }

    @staticmethod
    async def _receive_once() -> dict:
        return {"type": "http.request", "body": b"payload", "more_body": False}

    @staticmethod
    def _blocking_app(entered, release):
        """App that signals entry, waits for release, then answers 200."""

        async def inner(scope, receive, send):
            entered.set()
            await release.wait()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        return inner

    @pytest.mark.anyio
    async def test_exhausted_global_budget_is_503(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        first_response: list[dict] = []

        middleware = MaxRequestSizeMiddleware(
            self._blocking_app(entered, release),
            max_size=1024,
            max_in_flight=1,
            max_in_flight_per_ip=0,
        )

        async def first_send(message):
            first_response.append(message)

        first = asyncio.create_task(middleware(self._scope(), self._receive_once, first_send))
        await entered.wait()

        second: list[dict] = []

        async def second_send(message):
            second.append(message)

        await middleware(self._scope(peer="10.0.0.2"), self._receive_once, second_send)

        release.set()
        await first

        assert second[0]["status"] == 503
        assert first_response[0]["status"] == 200

    @pytest.mark.anyio
    async def test_a_large_json_body_takes_a_slot_too(self):
        """Regression: only multipart bodies were budgeted.

        A delta signature batch is JSON yet earns the large cap and is parsed
        whole in memory, so it must count against the same in-flight budget.
        """
        entered = asyncio.Event()
        release = asyncio.Event()
        suffix = "/files/delta/signatures"
        middleware = MaxRequestSizeMiddleware(
            self._blocking_app(entered, release),
            max_size=1024,
            metadata_max_size=16,
            large_body_suffixes=(suffix,),
            max_in_flight=1,
            max_in_flight_per_ip=0,
        )
        json_scope = {
            **self._scope(),
            "path": f"/api/v1/buckets/b{suffix}",
            "headers": [(b"content-type", b"application/json")],
        }

        async def ignore(message):
            pass

        first = asyncio.create_task(middleware(json_scope, self._receive_once, ignore))
        await entered.wait()
        second: list[dict] = []

        async def second_send(message):
            second.append(message)

        # Bounded: without the budget the second request enters the app and waits.
        second_call = middleware(
            {**json_scope, "client": ("10.0.0.2", 1)}, self._receive_once, second_send
        )
        try:
            await asyncio.wait_for(second_call, timeout=2)
        except TimeoutError:
            pass
        release.set()
        await first

        assert second[0]["status"] == 503
        assert middleware._in_flight == 0

    @pytest.mark.anyio
    async def test_budget_is_released_after_the_request(self):
        async def inner(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        middleware = MaxRequestSizeMiddleware(
            inner, max_size=1024, max_in_flight=1, max_in_flight_per_ip=1
        )

        for _ in range(3):
            sent: list[dict] = []

            async def send(message, bucket=sent):
                bucket.append(message)

            await middleware(self._scope(), self._receive_once, send)
            assert sent[0]["status"] == 200
        assert middleware._in_flight == 0
        assert len(middleware._in_flight_per_ip) == 0

    @pytest.mark.anyio
    async def test_per_ip_budget_does_not_block_another_client(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        middleware = MaxRequestSizeMiddleware(
            self._blocking_app(entered, release),
            max_size=1024,
            max_in_flight=0,
            max_in_flight_per_ip=1,
        )

        async def first_send(message):
            pass

        first = asyncio.create_task(
            middleware(self._scope(peer="10.0.0.1"), self._receive_once, first_send)
        )
        await entered.wait()

        same_ip: list[dict] = []
        other_ip: list[dict] = []

        async def same_send(message):
            same_ip.append(message)

        async def other_send(message):
            other_ip.append(message)

        await middleware(self._scope(peer="10.0.0.1"), self._receive_once, same_send)
        # Another client gets its own budget: the request runs (and blocks on the
        # app), so it is scheduled rather than awaited before the release.
        other = asyncio.create_task(
            middleware(self._scope(peer="10.0.0.2"), self._receive_once, other_send)
        )
        await asyncio.sleep(0)

        release.set()
        await first
        await other

        assert same_ip[0]["status"] == 503
        assert other_ip[0]["status"] == 200


class TestPreAuthBodyMiddleware:
    """The transfer body is authenticated before FastAPI reads a byte."""

    @staticmethod
    def _scope(headers, *, method="POST", path="/api/v1/buckets/b/files/upload"):
        return {
            "type": "http",
            "method": method,
            "path": path,
            "headers": headers,
            "client": ("127.0.0.1", 4321),
        }

    @staticmethod
    async def _call(middleware, scope, receive, sent):
        async def send(message):
            sent.append(message)

        await middleware(scope, receive, send)

    @pytest.mark.anyio
    async def test_unauthenticated_multipart_never_reads_the_body(self):
        from hsync_server.middleware import PreAuthBodyMiddleware

        called = False

        async def app(scope, receive, send):
            nonlocal called
            called = True

        async def receive():
            raise AssertionError("the gate must not read the body")

        sent: list[dict] = []
        middleware = PreAuthBodyMiddleware(app, large_body_suffixes=())
        await self._call(
            middleware,
            self._scope([(b"content-type", b"multipart/form-data; boundary=x")]),
            receive,
            sent,
        )

        assert sent[0]["status"] == 401
        assert (b"www-authenticate", b"Bearer") in sent[0]["headers"]
        assert sent[1]["body"] == b'{"detail": "Not authenticated"}'
        assert called is False

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        "authorization",
        [None, b"Basic abc", b"Bearer "],
        ids=["missing", "wrong-scheme", "empty-credential"],
    )
    async def test_the_refusal_matches_the_dependency(self, authorization):
        from hsync_server.middleware import PreAuthBodyMiddleware

        headers = [(b"content-type", b"multipart/form-data; boundary=x")]
        if authorization is not None:
            headers.append((b"authorization", authorization))

        async def app(scope, receive, send):  # pragma: no cover - not reached
            raise AssertionError("unauthenticated request reached the app")

        async def receive():
            raise AssertionError("the gate must not read the body")

        sent: list[dict] = []
        middleware = PreAuthBodyMiddleware(app, large_body_suffixes=())
        await self._call(middleware, self._scope(headers), receive, sent)

        assert sent[0]["status"] == 401
        assert (b"www-authenticate", b"Bearer") in sent[0]["headers"]

    @pytest.mark.anyio
    async def test_a_valid_token_is_forwarded_without_reading_first(self, monkeypatch):
        import hsync_server.middleware as mw

        seen: list[str] = []

        def fake_verify(token, store, *, client_key=None):
            seen.append(token)

        monkeypatch.setattr(mw, "verify_token", fake_verify)
        monkeypatch.setattr(mw, "get_auth_store", lambda: object())

        async def app(scope, receive, send):
            message = await receive()
            assert message["type"] == "http.request"
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        chunks = iter([{"type": "http.request", "body": b"abc", "more_body": False}])

        async def receive():
            return next(chunks)

        sent: list[dict] = []
        middleware = mw.PreAuthBodyMiddleware(app, large_body_suffixes=())
        await self._call(
            middleware,
            self._scope(
                [
                    (b"content-type", b"multipart/form-data; boundary=x"),
                    (b"authorization", b"Bearer good-token"),
                ]
            ),
            receive,
            sent,
        )

        assert seen == ["good-token"]
        assert sent[0]["status"] == 200

    @pytest.mark.anyio
    async def test_an_invalid_token_answers_the_api_error_envelope(self, monkeypatch):
        import hsync_server.middleware as mw
        from hsync_server.exceptions import InvalidApiKeyError

        def fake_verify(token, store, *, client_key=None):
            raise InvalidApiKeyError

        monkeypatch.setattr(mw, "verify_token", fake_verify)
        monkeypatch.setattr(mw, "get_auth_store", lambda: object())

        async def app(scope, receive, send):  # pragma: no cover - not reached
            raise AssertionError("invalid token reached the app")

        async def receive():
            raise AssertionError("the gate must not read the body")

        sent: list[dict] = []
        middleware = mw.PreAuthBodyMiddleware(app, large_body_suffixes=())
        await self._call(
            middleware,
            self._scope(
                [
                    (b"content-type", b"multipart/form-data; boundary=x"),
                    (b"authorization", b"Bearer bad"),
                ]
            ),
            receive,
            sent,
        )

        assert sent[0]["status"] == 401
        assert (b"www-authenticate", b"Bearer") not in sent[0]["headers"]
        assert sent[1]["body"] == b'{"error": "HSYNC-3001", "message": "Invalid API key"}'

    @pytest.mark.anyio
    async def test_a_metadata_body_is_not_gated(self):
        from hsync_server.middleware import PreAuthBodyMiddleware

        reached = False

        async def app(scope, receive, send):
            nonlocal reached
            reached = True
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        async def receive():
            return {"type": "http.request", "body": b"{}", "more_body": False}

        sent: list[dict] = []
        middleware = PreAuthBodyMiddleware(app, large_body_suffixes=())
        await self._call(
            middleware,
            self._scope([(b"content-type", b"application/json")], path="/api/v1/buckets/b/members"),
            receive,
            sent,
        )

        assert reached is True
        assert sent[0]["status"] == 200

    @pytest.mark.anyio
    async def test_a_websocket_scope_is_forwarded(self):
        from hsync_server.middleware import PreAuthBodyMiddleware

        reached = False

        async def app(scope, receive, send):
            nonlocal reached
            reached = True

        async def receive():  # pragma: no cover - not called
            raise AssertionError

        async def send(message):  # pragma: no cover - not called
            raise AssertionError

        middleware = PreAuthBodyMiddleware(app, large_body_suffixes=())
        await middleware({"type": "websocket", "path": "/ws"}, receive, send)

        assert reached is True


class TestStallDeadline:
    """A body receive that makes no progress is abandoned with 408."""

    @pytest.mark.anyio
    async def test_a_stalled_receive_is_aborted_and_the_slot_released(self):
        reached = False

        async def app(scope, receive, send):
            nonlocal reached
            reached = True
            await receive()

        async def receive():
            await asyncio.sleep(5)
            return {"type": "http.request", "body": b"", "more_body": False}

        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        middleware = MaxRequestSizeMiddleware(
            app,
            max_size=1024,
            max_in_flight=1,
            stall_timeout_s=0.01,
        )
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/upload",
            "headers": [(b"content-type", b"multipart/form-data; boundary=x")],
            "client": ("127.0.0.1", 1),
        }

        await middleware(scope, receive, send)

        assert reached is True
        assert sent[0]["status"] == 408
        assert (
            sent[1]["body"]
            == b'{"error": "HSYNC-1009", "message": "Request body receive timed out"}'
        )
        assert middleware._in_flight == 0

    @pytest.mark.anyio
    async def test_waiting_for_a_disconnect_after_the_body_has_no_deadline(self):
        """A streaming response listens for the disconnect for as long as it lasts."""
        messages = iter(
            [
                (0, {"type": "http.request", "body": b"", "more_body": False}),
                (0.1, {"type": "http.disconnect"}),
            ]
        )
        seen: list[str] = []

        async def receive():
            delay, message = next(messages)
            await asyncio.sleep(delay)
            return message

        async def app(scope, receive, send):
            seen.append((await receive())["type"])
            seen.append((await receive())["type"])

        middleware = MaxRequestSizeMiddleware(app, max_size=1024, stall_timeout_s=0.01)
        await middleware(
            {"type": "http", "method": "GET", "path": "/x", "headers": []}, receive, AsyncMock()
        )

        assert seen == ["http.request", "http.disconnect"]

    @pytest.mark.anyio
    async def test_budget_and_deadline_apply_without_a_size_cap(self):
        """HSYNC_MAX_UPLOAD_SIZE=0 lifts the size cap, not the other limits."""
        held: list[int] = []

        async def app(scope, receive, send):
            held.append(middleware._in_flight)
            await receive()

        async def receive():
            await asyncio.sleep(5)

        send = AsyncMock()
        middleware = MaxRequestSizeMiddleware(
            app, max_size=0, max_in_flight=1, stall_timeout_s=0.01
        )
        await middleware(
            {
                "type": "http",
                "method": "POST",
                "path": "/upload",
                "headers": [(b"content-type", b"multipart/form-data; boundary=x")],
                "client": ("127.0.0.1", 1),
            },
            receive,
            send,
        )

        assert held == [1]
        assert send.await_args_list[0].args[0]["status"] == 408
        assert middleware._in_flight == 0


class TestGateOrdering:
    """The pre-body gate wraps the size middleware: auth first, then the cap."""

    @staticmethod
    def _app() -> FastAPI:
        app = FastAPI()
        app.add_middleware(MaxRequestSizeMiddleware, max_size=10)
        app.add_middleware(PreAuthBodyMiddleware, large_body_suffixes=())

        @app.post("/upload")
        async def _upload() -> dict[str, bool]:
            return {"ok": True}

        return app

    def test_an_unauthenticated_oversized_body_is_401_not_413(self):
        client = TestClient(self._app())
        response = client.post(
            "/upload",
            content=b"x" * 100,
            headers={"content-type": "multipart/form-data; boundary=x"},
        )

        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"

    def test_an_authenticated_oversized_body_reaches_the_cap(self, monkeypatch):
        import hsync_server.middleware as mw

        monkeypatch.setattr(mw, "verify_token", lambda *a, **k: None)
        monkeypatch.setattr(mw, "get_auth_store", lambda: object())
        client = TestClient(self._app())
        response = client.post(
            "/upload",
            content=b"x" * 100,
            headers={
                "content-type": "multipart/form-data; boundary=x",
                "authorization": "Bearer token",
            },
        )

        assert response.status_code == 413


class TestDefaultRateLimitMiddleware:
    """Default limits apply to undecorated routes of included routers, once."""

    @staticmethod
    def _app(default: str = "2/minute") -> TestClient:
        from fastapi import APIRouter, Request, Response
        from slowapi import Limiter
        from slowapi.errors import RateLimitExceeded

        from hsync_server.rate_limiter import rate_limit_exceeded_handler

        limiter = Limiter(
            key_func=lambda request: "client", default_limits=[default], headers_enabled=True
        )
        router = APIRouter()

        @router.get("/plain/{name}")
        async def plain(name: str):
            return {"name": name}

        @router.get("/own")
        @limiter.limit("5/minute")
        async def own(request: Request, response: Response):
            return {"own": True}

        @router.get("/stream")
        async def stream():
            async def chunks():
                for part in (b"a" * 10, b"b" * 10, b"c" * 10):
                    yield part

            return StreamingResponse(chunks(), media_type="application/octet-stream")

        app = FastAPI()
        app.state.limiter = limiter
        app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)  # type: ignore[arg-type]
        # Included, as in the server: FastAPI then lists only the router wrapper
        # in app.routes, which is what hid the endpoints from slowapi.
        app.include_router(router)
        app.add_middleware(DefaultRateLimitMiddleware, routes=router.routes)
        return TestClient(app)

    def test_an_undecorated_route_gets_the_default_limit(self):
        client = self._app()

        # The budget is per URL (slowapi's default key style).
        codes = [client.get("/plain/x").status_code for _ in range(2)]
        refused = client.get("/plain/x")

        assert codes == [200, 200]
        assert refused.status_code == 429
        assert refused.json()["error"] == "Rate limit exceeded"
        assert "retry-after" in refused.headers

    def test_an_allowed_answer_carries_the_limit_headers(self):
        response = self._app().get("/plain/x")

        assert response.status_code == 200
        assert response.headers["x-ratelimit-limit"] == "2"
        assert response.headers["x-ratelimit-remaining"] == "1"

    def test_a_decorated_route_is_left_to_its_own_limit(self):
        client = self._app()

        codes = [client.get("/own").status_code for _ in range(6)]

        assert codes == [200] * 5 + [429]

    def test_a_streamed_body_reaches_the_client_whole(self):
        response = self._app().get("/stream")

        assert response.status_code == 200
        assert response.content == b"a" * 10 + b"b" * 10 + b"c" * 10

    def test_an_unknown_path_is_not_limited(self):
        client = self._app(default="1/minute")

        codes = [client.get("/missing").status_code for _ in range(3)]

        assert codes == [404, 404, 404]


class TestApiSecurityHeadersMiddleware:
    """API answers are inert in a browser; the console keeps its own policy."""

    @staticmethod
    def _app() -> FastAPI:
        app = FastAPI()
        app.add_middleware(ApiSecurityHeadersMiddleware)

        @app.get("/api/v1/buckets/{bucket}/files/download")
        async def download():
            return Response(b"<html></html>", media_type="application/octet-stream")

        @app.get("/health")
        async def health():
            return {"ok": True}

        @app.get("/admin/{rest:path}")
        async def console(rest: str):
            return Response("page", headers={"Content-Security-Policy": "default-src 'self'"})

        return app

    @pytest.mark.parametrize(
        "path", ["/api/v1/buckets/b/files/download", "/health", "/api/v1/nope"]
    )
    def test_api_paths_get_nosniff_and_a_sandbox_policy(self, path):
        response = TestClient(self._app()).get(path)

        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-security-policy"] == (
            "default-src 'none'; frame-ancestors 'none'; sandbox"
        )

    def test_the_console_keeps_its_own_policy(self):
        response = TestClient(self._app()).get("/admin/index.html")

        assert response.headers["content-security-policy"] == "default-src 'self'"
        assert "x-content-type-options" not in response.headers

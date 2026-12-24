# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Black-box tests for authentication, protocol-version and rate-limit use cases.

Drives the real server over HTTP only. Verifies the public auth/protocol/limit
behaviour without touching internals.

Requires HSYNC_BB_SERVER=1 to run.
"""

import os

import httpx
import pytest
from hsync_common.protocol.handshake import PROTOCOL_VERSION_REST

_BB_SERVER_ENABLED = os.environ.get("HSYNC_BB_SERVER") == "1"
_BB_SERVER_REASON = "Black-box server-mode tests require HSYNC_BB_SERVER=1"

pytestmark = [
    pytest.mark.usefixtures("bb_http"),
    pytest.mark.skipif(not _BB_SERVER_ENABLED, reason=_BB_SERVER_REASON),
]


class TestAuthAndProtocol:
    def test_valid_bearer_succeeds(self, bb_http: httpx.Client, bb_bucket: str):
        # Given a valid API key and an existing bucket
        # When querying the bucket
        r = bb_http.get(f"/api/v1/buckets/{bb_bucket}")

        # Then the request is authorized and returns the bucket info
        assert r.status_code == 200
        assert r.json()["name"] == bb_bucket

    def test_protocol_version_mismatch_rejected(self, bb_http: httpx.Client, bb_bucket: str):
        # Given a client advertising an incompatible REST protocol version
        # When querying files
        r = bb_http.get(
            f"/api/v1/buckets/{bb_bucket}/files",
            headers={"X-Protocol-Version": "api/999"},
        )

        # Then the server refuses with 426 and echoes the caller's own value, while
        # the server's version headers stay off by default (opt-in via
        # HSYNC_EXPOSE_VERSION_HEADERS): even a rejection must not advertise the
        # build (VersionMiddleware; pinned by tests/test_middleware.py).
        assert r.status_code == 426
        assert r.json()["client_protocol_version"] == "api/999"
        assert "X-Protocol-Version" not in r.headers
        assert "X-Server-Version" not in r.headers

    def test_matching_protocol_version_accepted(self, bb_http: httpx.Client, bb_bucket: str):
        """A request carrying the server's exact protocol version is accepted."""
        r = bb_http.get(
            f"/api/v1/buckets/{bb_bucket}/files",
            headers={"X-Protocol-Version": PROTOCOL_VERSION_REST},
        )
        assert r.status_code == 200

    @pytest.mark.parametrize(
        "version",
        [
            "api/0",  # older than current
            "api/2",  # newer than current
            "api/v1",  # different format
            "ws/1",  # wrong protocol channel
            "api/1.0",  # sub-version
            "api/1-rc1",  # pre-release marker
            "API/1",  # case-variant
        ],
    )
    def test_protocol_version_variants_rejected(
        self, bb_http: httpx.Client, bb_bucket: str, version: str
    ):
        """Every variant that is not exactly ``api/1`` must be rejected with 426."""
        r = bb_http.get(
            f"/api/v1/buckets/{bb_bucket}/files",
            headers={"X-Protocol-Version": version},
        )
        assert r.status_code == 426, f"expected 426 for version={version!r}, got {r.status_code}"

    def test_protocol_header_absent_still_succeeds(self, bb_http: httpx.Client):
        """A client without a protocol header is accepted (health checks, docs, …)."""
        r = bb_http.get("/api/v1/time")
        # The server MUST NOT 426 when the header is absent — only on explicit mismatch.
        assert r.status_code == 200

    def test_health_without_auth(self, live_server: tuple[str, str]):
        # Given a client with no API key
        base, _ = live_server
        # When hitting the health endpoint
        r = httpx.get(f"{base}/health", timeout=10.0)

        # Then it succeeds without authentication, with no payload
        assert r.status_code == 200
        assert r.content == b""

    def test_time_endpoint_returns_timestamp(self, bb_http: httpx.Client):
        # Given an authenticated client
        # When requesting the server time
        r = bb_http.get("/api/v1/time")

        # Then the shared time-authority body is returned: a numeric timestamp
        # and the reference the client must adopt
        assert r.status_code == 200
        body = r.json()
        assert isinstance(body["timestamp"], (int, float))
        assert body["timestamp"] > 0
        assert body["reference"] == "server"
        assert body["uncertainty_s"] is None
        assert body["age_s"] is None


class TestForwardedFor:
    def test_forwarded_for_from_loopback_cannot_spoof_an_admin_network(self, start_live_server):
        # Given admin tokens restricted to a network the test client is not in,
        # and no trusted proxy configured
        env = {"HSYNC_ADMIN_ALLOWED_NETWORKS": "203.0.113.0/24", "HSYNC_TRUSTED_PROXIES": ""}
        with start_live_server(env) as (base, api_key):
            auth = {"Authorization": f"Bearer {api_key}"}
            with httpx.Client(base_url=base, headers=auth, timeout=15.0) as c:
                # When the loopback client claims an allowed address in X-Forwarded-For
                r = c.get("/api/v1/admin/clients", headers={"X-Forwarded-For": "203.0.113.9"})

                # Then the header is ignored: the peer itself is checked and refused
                assert r.status_code == 403

    def test_same_host_proxy_is_trusted_by_default(self, start_live_server):
        # Given the default trusted proxies and admin tokens restricted to a
        # network the test client is not in
        env = {"HSYNC_ADMIN_ALLOWED_NETWORKS": "203.0.113.0/24"}
        with start_live_server(env) as (base, api_key):
            auth = {"Authorization": f"Bearer {api_key}"}
            with httpx.Client(base_url=base, headers=auth, timeout=15.0) as c:
                # When a loopback peer (a proxy on the host) forwards a client
                # in the allowed network, and when it forwards no client address
                forwarded = c.get(
                    "/api/v1/admin/clients", headers={"X-Forwarded-For": "203.0.113.9"}
                )
                direct = c.get("/api/v1/admin/clients")

                # Then the forwarded client is checked, and the bare peer is refused
                assert forwarded.status_code == 200
                assert direct.status_code == 403


class TestRateLimits:
    def test_upload_rate_limit_returns_429(self, start_live_server, bb_upload):
        # Given a server with a tiny upload rate limit
        with start_live_server({"HSYNC_RATE_LIMIT_UPLOAD": "2/minute"}) as (base, api_key):
            auth = {"Authorization": f"Bearer {api_key}"}
            with httpx.Client(base_url=base, headers=auth, timeout=15.0) as c:
                bucket = "bbrl"
                assert c.post("/api/v1/buckets", params={"bucket": bucket}).status_code == 201

                # When uploading beyond the allowed rate (limit is 2/minute)
                codes = []
                retry_after_seen = False
                # Upload 5 times: 2 should succeed, >=1 should be throttled
                for i in range(5):
                    r = bb_upload(c, bucket, f"f{i}.bin", b"x")
                    codes.append(r.status_code)
                    if r.status_code == 429:
                        assert "Retry-After" in r.headers
                        retry_after_seen = True

                # Then the rate limiter kicks in with proper headers
                accepted = sum(1 for c in codes if c == 201)
                assert 1 <= accepted <= 3  # exactly 2 ideal, but allow clock-skew
                assert 429 in codes
                assert retry_after_seen, "429 responses must carry Retry-After"

    def test_default_rate_limit_applies_to_routes_without_their_own(self, start_live_server):
        # Given a server with a tiny default limit and one bucket
        with start_live_server({"HSYNC_RATE_LIMIT_DEFAULT": "2/minute"}) as (base, api_key):
            auth = {"Authorization": f"Bearer {api_key}"}
            with httpx.Client(base_url=base, headers=auth, timeout=15.0) as c:
                assert c.post("/api/v1/buckets", params={"bucket": "bbdl"}).status_code == 201

                # When reading the bucket info (a route with no limit of its own)
                # more often than the default allows
                responses = [c.get("/api/v1/buckets/bbdl") for _ in range(4)]

                # Then the default limit refuses the excess with Retry-After
                codes = [r.status_code for r in responses]
                assert codes[0] == 200
                assert 429 in codes
                refused = next(r for r in responses if r.status_code == 429)
                assert "Retry-After" in refused.headers

    def test_download_rate_limit_returns_429(self, start_live_server, bb_upload):
        # Given a server with a tiny download rate limit and one uploaded file
        with start_live_server({"HSYNC_RATE_LIMIT_DOWNLOAD": "2/minute"}) as (base, api_key):
            auth = {"Authorization": f"Bearer {api_key}"}
            with httpx.Client(base_url=base, headers=auth, timeout=15.0) as c:
                bucket = "bbrldl"
                assert c.post("/api/v1/buckets", params={"bucket": bucket}).status_code == 201
                assert bb_upload(c, bucket, "f.bin", b"x").status_code == 201

                # When downloading beyond the allowed rate (limit is 2/minute)
                codes = []
                retry_after_seen = False
                for _i in range(5):
                    r = c.get(
                        f"/api/v1/buckets/{bucket}/files/download", params={"filename": "f.bin"}
                    )
                    codes.append(r.status_code)
                    if r.status_code == 429:
                        assert "Retry-After" in r.headers
                        retry_after_seen = True

                # Then the rate limiter kicks in with proper headers
                accepted = sum(1 for c in codes if c == 200)
                assert 1 <= accepted <= 3
                assert 429 in codes
                assert retry_after_seen, "429 responses must carry Retry-After"


class TestAuthNegativesProtectedRoute:
    """Auth failures on a protected route (file listing), not just public endpoints."""

    def test_missing_authorization_returns_401(self, bb_http: httpx.Client, bb_bucket: str):
        # Given a bucket that exists
        # When listing files without any Authorization header
        r = httpx.get(
            f"{bb_http.base_url}/api/v1/buckets/{bb_bucket}/files",
            timeout=15.0,
        )

        # Then the server rejects the request as an authentication failure
        assert r.status_code == 401

    def test_empty_bearer_returns_401(self, bb_http: httpx.Client, bb_bucket: str):
        # Given a bucket that exists
        # When listing files with a Bearer scheme and no token
        # ("Bearer " with a trailing space is an illegal HTTP header value
        # and is rejected by httpx before the request is sent)
        r = httpx.get(
            f"{bb_http.base_url}/api/v1/buckets/{bb_bucket}/files",
            headers={"Authorization": "Bearer"},
            timeout=15.0,
        )

        # Then the server rejects the request as an authentication failure
        assert r.status_code == 401

    def test_wrong_key_returns_401(self, bb_http: httpx.Client, bb_bucket: str):
        # Given a bucket that exists
        # When listing files with a wrong API key
        r = httpx.get(
            f"{bb_http.base_url}/api/v1/buckets/{bb_bucket}/files",
            headers={"Authorization": "Bearer hs_wrong_key_0123456789abcdef"},
            timeout=15.0,
        )

        # Then the server rejects the request as an authentication failure
        assert r.status_code == 401

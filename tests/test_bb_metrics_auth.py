# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Black-box test for the authenticated Prometheus ``/metrics`` endpoint.

Requires ``HSYNC_BB_SERVER=1`` to run.
"""

import os

import httpx
import pytest

_BB_SERVER_ENABLED = os.environ.get("HSYNC_BB_SERVER") == "1"
_BB_SERVER_REASON = "Black-box server-mode tests require HSYNC_BB_SERVER=1"

pytestmark = pytest.mark.skipif(not _BB_SERVER_ENABLED, reason=_BB_SERVER_REASON)


class TestMetricsEndpoint:
    def test_unauthenticated_metrics_are_refused(self, live_server: tuple[str, str]):
        # Given a caller with no account token
        base, _ = live_server

        # When it reads the monitoring endpoint anonymously
        r = httpx.get(f"{base}/metrics", timeout=10.0)

        # Then the exposition is not disclosed
        assert r.status_code in (401, 403), r.text
        assert "hsync_" not in r.text

    def test_authenticated_metrics_are_prometheus_text(self, bb_http):
        # Given an authenticated admin client
        # When it reads the monitoring endpoint
        r = bb_http.get("/metrics")

        # Then the endpoint answers with a Prometheus exposition document
        assert r.status_code == 200, r.text
        assert r.headers["content-type"].startswith("text/plain")
        assert "# HELP" in r.text
        # …and never leaks the bearer credential it was authenticated with.
        assert "Bearer" not in r.text

    def test_a_client_token_cannot_read_the_metrics(self, bb_http):
        # Given a client account created by the admin (its token is returned once)
        created = bb_http.post(
            "/api/v1/admin/clients", json={"name": "metrics-client", "role": "client"}
        )
        assert created.status_code == 201, created.text
        account = created.json()

        # When it reads the cross-tenant exposition
        r = bb_http.get("/metrics", headers={"Authorization": f"Bearer {account['token']}"})

        # Then it is refused like the admin API
        assert r.status_code == 403
        assert "hsync_" not in r.text

        assert bb_http.delete(f"/api/v1/admin/clients/{account['id']}").status_code == 200

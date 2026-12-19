"""
Tests for hsync_server.api.health module.
"""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from hsync_server.api import health
from hsync_server.routers import public_router


@pytest.fixture
def app():
    """Create a test FastAPI app."""
    test_app = FastAPI()
    test_app.include_router(public_router)
    return test_app


@pytest.fixture
async def client(app):
    """Create an async test client."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


class TestHealthEndpoint:
    """Tests for the health check endpoint."""

    @pytest.mark.asyncio
    async def test_health_check_returns_200(self, client):
        """Test that health endpoint returns 200 OK."""
        response = await client.get("/health")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_health_check_returns_empty_body(self, client):
        """Test that health endpoint returns empty response body."""
        response = await client.get("/health")
        assert response.text == ""

    @pytest.mark.asyncio
    async def test_health_check_content_type(self, client):
        """Test that health endpoint returns plain text content type."""
        response = await client.get("/health")
        assert "text/plain" in response.headers.get("content-type", "")


class TestHealthBandwidthProbeBudget:
    """The unauthenticated bandwidth probe is budgeted per client network."""

    @pytest.mark.asyncio
    async def test_probes_past_the_budget_answer_429(self, client, monkeypatch):
        from hsync_common.ratelimit import TokenBucketLimiter

        monkeypatch.setattr(health, "_probe_budget", TokenBucketLimiter(2, 2, 60.0))

        sizes = [len((await client.get("/health", params={"size": 16})).content) for _ in range(2)]
        refused = await client.get("/health", params={"size": 16})

        assert sizes == [16, 16]
        assert refused.status_code == 429
        assert int(refused.headers["Retry-After"]) >= 1
        # The plain readiness probe is never refused.
        assert (await client.get("/health")).status_code == 200

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Operator views and actions of the admin API (ADR-0067).

Server overview, effective configuration, live connections, maintenance and the
audit trail, driven through the real application over ASGI: what an operator or
the web console observes, including which requests the audit trail records.
"""

from __future__ import annotations

import json
import os
import stat
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from hsync_common.protocol.rest import (
    HEADER_ADMIN_CSRF,
    REST_ADMIN_AUDIT_PATH,
    REST_ADMIN_CLIENTS_PATH,
    REST_ADMIN_CONFIG_PATH,
    REST_ADMIN_CONNECTIONS_PATH,
    REST_ADMIN_HISTORY_PRUNE_PATH,
    REST_ADMIN_OVERVIEW_PATH,
    REST_ADMIN_PRUNE_BACKUPS_PATH,
    REST_ADMIN_PRUNE_CONFLICTS_PATH,
    REST_ADMIN_SESSION_PATH,
    REST_BUCKETS_PREFIX,
    rest_bucket_base,
)
from httpx import ASGITransport, AsyncClient

from hsync_server import config, server_info
from hsync_server.api.connection_manager import ConnectionEntry, bucket_manager
from hsync_server.auth import AuthContext
from hsync_server.auth_store import get_auth_store
from hsync_server.config import get_settings
from hsync_server.constants import BACKUP_SUFFIX
from hsync_server.main import app
from hsync_server.ssl_utils import ensure_certificates
from tests.conftest import TEST_ADMIN_SECRET

BUCKET = "photos"


@pytest.fixture
async def admin(test_headers) -> AsyncGenerator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test", headers=test_headers
    ) as client:
        yield client


@pytest.fixture
async def anonymous() -> AsyncGenerator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        yield client


@pytest.fixture
def bucket_root() -> Path:
    # Through the module, at call time: the isolation fixture rebinds it there.
    root = Path(config.get_buckets_path()) / BUCKET
    root.mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture
def live_connection():
    """Register one WebSocket session in the global registry, then remove it."""
    websocket = MagicMock()
    websocket.close = AsyncMock()
    ctx = AuthContext(id="acc1", name="alice", role="client", key_generation=1)
    manager = bucket_manager.get_manager(BUCKET)
    manager.active_connections["cid-1"] = ConnectionEntry(
        websocket=websocket,
        ctx=ctx,
        bucket=BUCKET,
        device_name="Alice laptop",
        address="192.0.2.7",
        connected_at=1000.0,
    )
    try:
        yield websocket
    finally:
        manager.active_connections.pop("cid-1", None)
        bucket_manager._prune_empty_managers()


def _old_file(path: Path, payload: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    old = time.time() - 30 * 86400
    os.utime(path, (old, old))
    return path


class TestAdminOnly:
    @pytest.mark.parametrize(
        "path", [REST_ADMIN_OVERVIEW_PATH, REST_ADMIN_CONFIG_PATH, REST_ADMIN_AUDIT_PATH]
    )
    async def test_client_token_is_forbidden(self, anonymous, path):
        _, token = get_auth_store().create_account("alice", "client", None)
        response = await anonymous.get(path, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 403

    async def test_no_credential_is_unauthenticated(self, anonymous):
        assert (await anonymous.get(REST_ADMIN_OVERVIEW_PATH)).status_code == 401

    async def test_admin_answers_are_never_cached(self, admin, anonymous):
        # One-time tokens and the CSRF token travel in these bodies.
        created = await admin.post(REST_ADMIN_CLIENTS_PATH, json={"name": "nocache"})
        assert created.headers["cache-control"] == "no-store"
        assert (await admin.get(REST_ADMIN_CONFIG_PATH)).headers["cache-control"] == "no-store"
        refused = await anonymous.get(REST_ADMIN_OVERVIEW_PATH)
        assert refused.headers["cache-control"] == "no-store"


class TestOverview:
    async def test_reports_counts_disk_and_uptime(self, admin, bucket_root, live_connection):
        get_auth_store().create_account("alice", "client", None)
        server_info.mark_started()
        body = (await admin.get(REST_ADMIN_OVERVIEW_PATH)).json()
        assert body["accounts"] == {"total": 2, "active": 2, "admins": 1}
        assert body["buckets"] == 1
        assert body["connections"] == 1
        assert body["uptime_seconds"] >= 0
        assert body["disk"]["total_bytes"] >= body["disk"]["free_bytes"] > 0
        assert body["tls"] == {"enabled": False, "fingerprint": None, "not_valid_after": None}

    async def test_reports_the_served_certificate(self, admin, tmp_path, monkeypatch):
        cert_path, _ = ensure_certificates(str(tmp_path))
        summary = server_info.read_certificate_summary(cert_path)
        monkeypatch.setattr(server_info, "_served_certificate", summary)
        body = (await admin.get(REST_ADMIN_OVERVIEW_PATH)).json()
        assert summary is not None
        assert body["tls"]["fingerprint"] == summary.fingerprint
        assert body["tls"]["fingerprint"].startswith("sha256:")
        assert body["tls"]["not_valid_after"] > time.time()


class TestCertificateSummary:
    def test_unreadable_certificate_has_no_summary(self, tmp_path):
        assert server_info.read_certificate_summary(tmp_path / "missing.crt") is None
        (tmp_path / "bad.crt").write_text("not a certificate")
        assert server_info.read_certificate_summary(tmp_path / "bad.crt") is None


class TestConfig:
    async def test_effective_values_with_secrets_redacted(self, admin, monkeypatch):
        monkeypatch.setenv("HSYNC_ADMIN_KEY", TEST_ADMIN_SECRET)
        monkeypatch.setenv("HSYNC_TOMBSTONE_TTL_DAYS", "7")
        get_settings.cache_clear()
        view = (await admin.get(REST_ADMIN_CONFIG_PATH)).json()
        entries = {e["name"]: e for e in view["entries"]}
        assert view["restart_required"] is False
        assert entries["HSYNC_ADMIN_KEY"]["value"] == "<redacted>"
        assert entries["HSYNC_ADMIN_KEY"]["kind"] == "secret"
        assert TEST_ADMIN_SECRET not in str(view)
        ttl = entries["HSYNC_TOMBSTONE_TTL_DAYS"]
        assert (ttl["value"], ttl["source"], ttl["editable"]) == (7, "environment", False)
        assert entries["HSYNC_WEBUI_ENABLED"] == {
            "name": "HSYNC_WEBUI_ENABLED",
            "group": "security",
            "kind": "boolean",
            "choices": None,
            "minimum": None,
            "maximum": None,
            "value": True,
            "default": True,
            "source": "default",
            "fixed": True,
            "editable": False,
            "apply": "restart",
            "pending_restart": False,
            "running_value": None,
            "description": entries["HSYNC_WEBUI_ENABLED"]["description"],
        }

    async def test_entries_describe_how_to_edit_them(self, admin):
        view = (await admin.get(REST_ADMIN_CONFIG_PATH)).json()
        entries = {e["name"]: e for e in view["entries"]}
        assert [e["group"] for e in view["entries"]][0] == "network"
        assert entries["HSYNC_LOG_LEVEL"]["kind"] == "choice"
        assert entries["HSYNC_LOG_LEVEL"]["choices"] == [
            "debug",
            "info",
            "warning",
            "error",
            "critical",
        ]
        assert entries["HSYNC_MAX_UPLOAD_SIZE"]["kind"] == "bytes"
        heartbeat = entries["HSYNC_WS_HEARTBEAT_INTERVAL"]
        assert (heartbeat["kind"], heartbeat["minimum"], heartbeat["apply"]) == (
            "integer",
            5,
            "live",
        )
        assert entries["HSYNC_PORT"]["maximum"] == 65535

    async def test_a_live_change_applies_at_once_and_is_stored(self, admin):
        response = await admin.patch(
            REST_ADMIN_CONFIG_PATH, json={"values": {"HSYNC_MAX_CONCURRENT_DOWNLOADS": "8"}}
        )
        assert response.status_code == 200
        entry = _entry(response.json(), "HSYNC_MAX_CONCURRENT_DOWNLOADS")
        assert (entry["value"], entry["source"], entry["editable"]) == (8, "console", True)
        assert get_settings().max_concurrent_downloads == 8
        stored = config.overrides_path()
        assert json.loads(stored.read_text()) == {"HSYNC_MAX_CONCURRENT_DOWNLOADS": 8}
        assert stat.S_IMODE(stored.stat().st_mode) == 0o600

    async def test_null_restores_the_default(self, admin):
        await admin.patch(REST_ADMIN_CONFIG_PATH, json={"values": {"HSYNC_DELTA_ENABLED": False}})
        response = await admin.patch(
            REST_ADMIN_CONFIG_PATH, json={"values": {"HSYNC_DELTA_ENABLED": None}}
        )
        entry = _entry(response.json(), "HSYNC_DELTA_ENABLED")
        assert (entry["value"], entry["source"]) == (True, "default")
        assert not config.overrides_path().exists()

    async def test_a_restart_setting_reports_the_pending_restart(self, admin):
        config.mark_running()
        response = await admin.patch(
            REST_ADMIN_CONFIG_PATH, json={"values": {"HSYNC_RATE_LIMIT_UPLOAD": "50/minute"}}
        )
        view = response.json()
        entry = _entry(view, "HSYNC_RATE_LIMIT_UPLOAD")
        assert view["restart_required"] is True
        assert (entry["value"], entry["pending_restart"], entry["running_value"]) == (
            "50/minute",
            True,
            "200/minute",
        )

    async def test_a_restart_setting_keeps_its_startup_value_until_then(self, admin):
        config.mark_running()
        values = {
            "HSYNC_MAX_UPLOAD_SIZE": 5,
            "HSYNC_CORS_ENABLED": True,
            "HSYNC_CORS_ORIGINS": "https://app.example.com",
            "HSYNC_TOMBSTONE_TTL_DAYS": 1,
        }
        before = (
            config.get_max_upload_size(),
            config.get_cors_enabled(),
            config.get_cors_origins(),
            config.get_tombstone_ttl_days(),
        )
        response = await admin.patch(REST_ADMIN_CONFIG_PATH, json={"values": values})
        assert response.status_code == 200
        assert all(_entry(response.json(), name)["pending_restart"] for name in values)
        assert before == (
            config.get_max_upload_size(),
            config.get_cors_enabled(),
            config.get_cors_origins(),
            config.get_tombstone_ttl_days(),
        )
        config.mark_running()  # the restart
        assert config.get_max_upload_size() == 5
        assert config.get_cors_origins() == ["https://app.example.com"]

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("HSYNC_RATE_LIMIT_UPLOAD", "0/minute"),
            ("HSYNC_RATE_LIMIT_DEFAULT", "10/second;0/hour"),
            ("HSYNC_RATE_LIMIT_WS_MESSAGES", "0/second"),
            ("HSYNC_BODY_STALL_TIMEOUT_SECONDS", -5),
            ("HSYNC_MAX_STORAGE_PER_ACCOUNT", -5),
            ("HSYNC_BODY_STALL_TIMEOUT_SECONDS", "inf"),
            ("HSYNC_MAX_STORAGE_PER_ACCOUNT", ""),
            ("HSYNC_MIN_FREE_DISK_SPACE", " "),
            ("HSYNC_CORS_ORIGINS", "*"),
            ("HSYNC_CORS_ORIGINS", "https://app.example.com/"),
            ("HSYNC_CORS_ORIGINS", "https://app.example.com, app.example.com"),
        ],
    )
    async def test_values_that_would_misbehave_are_refused(self, admin, name, value):
        response = await admin.patch(REST_ADMIN_CONFIG_PATH, json={"values": {name: value}})
        assert response.status_code == 400
        assert set(response.json()["details"]["fields"]) == {name}
        assert not config.overrides_path().exists()

    @pytest.mark.parametrize(
        ("name", "reason"),
        [
            ("HSYNC_ADMIN_ALLOWED_NETWORKS", "environment or env-file"),
            ("HSYNC_RATE_LIMIT_ADMIN", "environment or env-file"),
            ("HSYNC_RATE_LIMIT_AUTH", "environment or env-file"),
            ("HSYNC_BUCKETS", "environment or env-file"),
            ("HSYNC_NOPE", "Unknown setting"),
        ],
    )
    async def test_critical_and_unknown_settings_are_refused(self, admin, name, reason):
        response = await admin.patch(REST_ADMIN_CONFIG_PATH, json={"values": {name: "x"}})
        assert response.status_code == 400
        assert reason in response.json()["details"]["fields"][name]
        assert not config.overrides_path().exists()

    async def test_a_setting_from_the_environment_is_locked(self, admin, monkeypatch):
        monkeypatch.setenv("HSYNC_DELTA_ENABLED", "false")
        response = await admin.patch(
            REST_ADMIN_CONFIG_PATH, json={"values": {"HSYNC_DELTA_ENABLED": True}}
        )
        assert response.status_code == 400
        assert "HSYNC_DELTA_ENABLED" in response.json()["details"]["fields"]["HSYNC_DELTA_ENABLED"]

    async def test_a_stored_value_the_environment_overrides_is_kept(self, admin, monkeypatch):
        config.overrides_path().write_text(json.dumps({"HSYNC_WS_AUTH_TIMEOUT": 20}))
        monkeypatch.setenv("HSYNC_WS_AUTH_TIMEOUT", "30")
        get_settings.cache_clear()
        response = await admin.patch(
            REST_ADMIN_CONFIG_PATH, json={"values": {"HSYNC_DELTA_ENABLED": False}}
        )
        assert response.status_code == 200
        assert _entry(response.json(), "HSYNC_WS_AUTH_TIMEOUT")["source"] == "environment"
        assert json.loads(config.overrides_path().read_text()) == {
            "HSYNC_DELTA_ENABLED": False,
            "HSYNC_WS_AUTH_TIMEOUT": 20,
        }

    async def test_invalid_values_change_nothing(self, admin):
        response = await admin.patch(
            REST_ADMIN_CONFIG_PATH,
            json={
                "values": {
                    "HSYNC_RATE_LIMIT_DEFAULT": "lots",
                    "HSYNC_WS_HEARTBEAT_INTERVAL": 1,
                    "HSYNC_COMPRESSION_ENABLED": False,
                }
            },
        )
        assert response.status_code == 400
        fields = response.json()["details"]["fields"]
        assert set(fields) == {"HSYNC_RATE_LIMIT_DEFAULT", "HSYNC_WS_HEARTBEAT_INTERVAL"}
        assert fields["HSYNC_RATE_LIMIT_DEFAULT"].startswith("expected")
        assert not config.overrides_path().exists()
        assert get_settings().compression_enabled is True


class TestStoredSettings:
    def test_the_environment_wins_over_the_console(self, monkeypatch):
        config.overrides_path().write_text(json.dumps({"HSYNC_WS_AUTH_TIMEOUT": 20}))
        get_settings.cache_clear()
        assert get_settings().ws_auth_timeout == 20
        monkeypatch.setenv("HSYNC_WS_AUTH_TIMEOUT", "30")
        get_settings.cache_clear()
        assert get_settings().ws_auth_timeout == 30

    def test_critical_settings_are_never_read_from_the_file(self):
        config.overrides_path().write_text(json.dumps({"HSYNC_PORT": 1234}))
        get_settings.cache_clear()
        assert get_settings().port != 1234

    def test_an_unreadable_file_is_ignored(self):
        config.overrides_path().write_text("{not json")
        get_settings.cache_clear()
        assert get_settings().ws_auth_timeout == 10


def _entry(view: dict, name: str) -> dict:
    return next(entry for entry in view["entries"] if entry["name"] == name)


class TestConnections:
    async def test_lists_live_sessions(self, admin, live_connection):
        rows = (await admin.get(REST_ADMIN_CONNECTIONS_PATH)).json()
        assert rows == [
            {
                "cid": "cid-1",
                "bucket": BUCKET,
                "account_id": "acc1",
                "account_name": "alice",
                "device_name": "Alice laptop",
                "address": "192.0.2.7",
                "connected_at": 1000,
            }
        ]

    async def test_close_ends_one_session_with_a_reconnect_code(self, admin, live_connection):
        response = await admin.delete(f"{REST_ADMIN_CONNECTIONS_PATH}/{BUCKET}/cid-1")
        assert response.status_code == 204
        assert (await admin.get(REST_ADMIN_CONNECTIONS_PATH)).json() == []
        await _drain()
        live_connection.close.assert_awaited_once_with(
            code=1012, reason="Disconnected by an administrator"
        )

    async def test_close_unknown_session_is_not_found(self, admin):
        response = await admin.delete(f"{REST_ADMIN_CONNECTIONS_PATH}/{BUCKET}/nope")
        assert response.status_code == 404


async def _drain() -> None:
    """Let the fire-and-forget close task run."""
    import asyncio

    for _ in range(3):
        await asyncio.sleep(0)


class TestPruneConflicts:
    async def test_dry_run_is_the_default_and_keeps_the_file(self, admin, bucket_root):
        copy = _old_file(bucket_root / "docs" / "a_conflicted_copy_20200101T000000Z_cid1.txt")
        response = await admin.post(REST_ADMIN_PRUNE_CONFLICTS_PATH, json={"older_than_days": 7})
        assert response.status_code == 200
        assert response.json() == {
            "dry_run": True,
            "count": 1,
            "paths": [
                {"bucket": BUCKET, "path": "docs/a_conflicted_copy_20200101T000000Z_cid1.txt"}
            ],
        }
        assert copy.exists()

    async def test_explicit_run_deletes_only_old_copies(self, admin, bucket_root):
        old = _old_file(bucket_root / "b_conflicted_copy_20200101T000000Z_cid1.txt")
        fresh = bucket_root / "c_conflicted_copy_20200101T000000Z_cid1.txt"
        fresh.write_bytes(b"new")
        plain = _old_file(bucket_root / "plain.txt")
        response = await admin.post(
            REST_ADMIN_PRUNE_CONFLICTS_PATH,
            json={"older_than_days": 7, "bucket": BUCKET, "dry_run": False},
        )
        assert response.json()["count"] == 1
        assert not old.exists()
        assert fresh.exists()
        assert plain.exists()

    async def test_missing_bucket_is_not_found(self, admin):
        response = await admin.post(
            REST_ADMIN_PRUNE_CONFLICTS_PATH, json={"older_than_days": 7, "bucket": "nope"}
        )
        assert response.status_code == 404

    async def test_malformed_bucket_is_refused(self, admin):
        response = await admin.post(
            REST_ADMIN_PRUNE_CONFLICTS_PATH, json={"older_than_days": 7, "bucket": "../etc"}
        )
        assert response.status_code == 400

    async def test_negative_age_is_refused(self, admin):
        response = await admin.post(REST_ADMIN_PRUNE_CONFLICTS_PATH, json={"older_than_days": -1})
        assert response.status_code in (400, 422)


class TestPruneBackups:
    async def test_snapshot_whose_primary_survives_is_pruned(self, admin, bucket_root):
        (bucket_root / "a.txt").write_bytes(b"live")
        snapshot = _old_file(bucket_root / f"a.txt{BACKUP_SUFFIX}")
        response = await admin.post(
            REST_ADMIN_PRUNE_BACKUPS_PATH, json={"older_than_days": 1, "dry_run": False}
        )
        assert response.json()["paths"] == [{"bucket": BUCKET, "path": f"a.txt{BACKUP_SUFFIX}"}]
        assert not snapshot.exists()


class TestPruneHistory:
    async def test_reports_an_empty_store(self, admin):
        response = await admin.post(REST_ADMIN_HISTORY_PRUNE_PATH, json={})
        assert response.status_code == 200
        assert response.json() == {
            "dry_run": True,
            "removed": 0,
            "freed_bytes": 0,
            "storage_bytes": 0,
        }

    async def test_malformed_bucket_is_refused(self, admin):
        response = await admin.post(REST_ADMIN_HISTORY_PRUNE_PATH, json={"bucket": "../x"})
        assert response.status_code == 400


class TestAuditTrail:
    async def _entries(self, admin) -> list[dict]:
        return (await admin.get(REST_ADMIN_AUDIT_PATH)).json()["entries"]

    async def test_admin_change_is_recorded_with_its_outcome(self, admin):
        await admin.post(REST_ADMIN_CLIENTS_PATH, json={"name": "bob"})
        await admin.post(REST_ADMIN_CLIENTS_PATH, json={"name": "bob"})
        newest, oldest = (await self._entries(admin))[:2]
        assert oldest["status"] == 201
        assert newest["status"] == 409
        assert newest["method"] == "POST"
        assert newest["path"] == REST_ADMIN_CLIENTS_PATH
        assert newest["actor_name"] == "admin"
        assert newest["via"] == "token"
        assert newest["address"] == "127.0.0.1"

    async def test_reads_are_not_recorded(self, admin):
        await admin.get(REST_ADMIN_CLIENTS_PATH)
        await admin.get(REST_ADMIN_OVERVIEW_PATH)
        assert await self._entries(admin) == []

    async def test_refused_login_is_recorded_without_its_token(self, admin, anonymous):
        await anonymous.post(REST_ADMIN_SESSION_PATH, json={"token": "hs_x_secretvalue"})
        [entry] = await self._entries(admin)
        assert entry["status"] == 401
        assert entry["actor_id"] is None
        assert entry["via"] is None
        assert "secretvalue" not in str(entry)

    async def test_login_is_attributed_to_its_account(self, admin, anonymous, test_token):
        _, client_token = get_auth_store().create_account("dave", "client", None)
        await anonymous.post(REST_ADMIN_SESSION_PATH, json={"token": client_token})
        await anonymous.post(REST_ADMIN_SESSION_PATH, json={"token": test_token})
        granted, refused = (await self._entries(admin))[:2]
        assert (granted["actor_name"], granted["via"], granted["status"]) == ("admin", "token", 201)
        assert (refused["actor_name"], refused["via"], refused["status"]) == ("dave", "token", 403)

    async def test_console_session_is_recorded_as_such(self, admin, anonymous, test_token):
        login = (await anonymous.post(REST_ADMIN_SESSION_PATH, json={"token": test_token})).json()
        await anonymous.post(
            REST_ADMIN_CLIENTS_PATH,
            json={"name": "carol"},
            headers={HEADER_ADMIN_CSRF: login["csrf_token"]},
        )
        newest = (await self._entries(admin))[0]
        assert newest["via"] == "session"
        assert newest["status"] == 201

    async def test_admin_bucket_change_is_recorded_but_a_client_one_is_not(self, admin, anonymous):
        _, token = get_auth_store().create_account("alice", "client", None)
        await anonymous.post(
            REST_BUCKETS_PREFIX,
            json={"bucket": "alices"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert await self._entries(admin) == []
        response = await admin.delete(f"{rest_bucket_base('alices')}?confirm=true")
        [entry] = await self._entries(admin)
        assert entry["status"] == response.status_code
        assert entry["path"].startswith(rest_bucket_base("alices"))

    async def test_pages_newest_first(self, admin):
        for name in ("u1", "u2", "u3"):
            await admin.post(REST_ADMIN_CLIENTS_PATH, json={"name": name})
        first = (await admin.get(REST_ADMIN_AUDIT_PATH, params={"limit": 2})).json()
        assert len(first["entries"]) == 2
        assert first["next_before"] == first["entries"][-1]["id"]
        rest = (
            await admin.get(
                REST_ADMIN_AUDIT_PATH, params={"limit": 2, "before": first["next_before"]}
            )
        ).json()
        assert len(rest["entries"]) == 1
        assert rest["next_before"] is None
        ids = [e["id"] for e in first["entries"] + rest["entries"]]
        assert ids == sorted(ids, reverse=True)

    async def test_a_trail_that_fills_its_last_page_exactly_has_no_next_page(self, admin):
        for name in ("u1", "u2"):
            await admin.post(REST_ADMIN_CLIENTS_PATH, json={"name": name})
        page = (await admin.get(REST_ADMIN_AUDIT_PATH, params={"limit": 2})).json()
        assert len(page["entries"]) == 2
        assert page["next_before"] is None

    async def test_trail_is_bounded(self, admin, monkeypatch):
        from hsync_server.auth_store import audit

        monkeypatch.setattr(audit, "AUDIT_MAX_ROWS", 2)
        for name in ("u1", "u2", "u3"):
            await admin.post(REST_ADMIN_CLIENTS_PATH, json={"name": name})
        assert len(await self._entries(admin)) == 2

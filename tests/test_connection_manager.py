"""
Tests for ConnectionManager and BucketConnectionManager.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hsync_common.models.event import Event, EventName
from hsync_common.models.file import File

from hsync_server.api.connection_manager import (
    BucketConnectionManager,
    ConnectionEntry,
    ConnectionManager,
)
from hsync_server.auth import AuthContext


def _entry(ws, account_id="acct1", gen=1, bucket="bucket1", key_kind="active", prior_expires=None):
    """Helper to create a ConnectionEntry."""
    ctx = AuthContext(
        id=account_id,
        name=account_id,
        role="client",
        key_generation=gen,
        key_kind=key_kind,
        prior_expires_at=prior_expires,
    )
    return ConnectionEntry(
        websocket=ws,
        ctx=ctx,
        bucket=bucket,
        device_name="test-device",
        address="127.0.0.1",
        connected_at=0.0,
    )


class TestConnectionManager:
    """Tests for ConnectionManager class."""

    @pytest.fixture
    def manager(self):
        """Create a ConnectionManager instance."""
        return ConnectionManager()

    @pytest.fixture
    def mock_websocket(self):
        """Create a mock WebSocket."""
        ws = AsyncMock()
        ws.accept = AsyncMock()
        ws.send_json = AsyncMock()
        return ws

    def test_disconnect(self, manager):
        """Test disconnecting a client."""
        manager.active_connections["client1"] = _entry(MagicMock())
        manager.disconnect("client1")

        assert "client1" not in manager.active_connections

    def test_disconnect_nonexistent(self, manager):
        """Disconnecting an unknown client leaves the connection table untouched."""
        manager.active_connections["client1"] = _entry(MagicMock())

        assert manager.disconnect("nonexistent") is None
        assert set(manager.active_connections) == {"client1"}

    def test_disconnect_with_websocket_only_evicts_same_socket(self, manager):
        """Cleanup of an older socket must not evict a newer registration
        that reused the same cid."""
        old_ws, new_ws = MagicMock(), MagicMock()
        manager.active_connections["client1"] = _entry(new_ws)

        manager.disconnect("client1", old_ws)  # stale cleanup: must be a no-op
        assert manager.active_connections["client1"].websocket is new_ws

        manager.disconnect("client1", new_ws)  # owner cleanup: evicts
        assert "client1" not in manager.active_connections

    @pytest.mark.asyncio
    async def test_send_message_tolerates_mutation_and_dead_sockets(self, manager):
        """A dead socket mid-broadcast is evicted without aborting delivery,
        and a concurrent disconnect during iteration must not raise."""
        from unittest.mock import MagicMock, patch

        dead = AsyncMock()
        dead.send_json.side_effect = RuntimeError("socket closed")
        live = AsyncMock()

        manager.active_connections = {
            "sender": _entry(AsyncMock()),
            "dead": _entry(dead),
            "live": _entry(live),
        }

        file = File(
            filepath="/buckets/test/test.txt", size=100, sha256sum="abc", permissions="-rw-r--r--"
        )
        event = Event(
            cid="sender", localpath="/buckets/test", bucket="test", name=EventName.added, src=file
        )

        # Mock the auth store so all connections pass the access re-check.
        mock_store = MagicMock()
        mock_acct = MagicMock()
        mock_acct.status = "active"
        mock_acct.role = "client"
        mock_acct.key_generation = 1
        mock_acct.key_expires_at = None
        mock_store.get_account.return_value = mock_acct
        mock_store.has_access.return_value = True

        with patch("hsync_server.api.connection_manager.get_auth_store", return_value=mock_store):
            await manager.send_message(event)

        live.send_json.assert_called_once()
        assert "dead" not in manager.active_connections

    @pytest.mark.asyncio
    async def test_send_message_broadcasts_to_others(self, manager):
        """Test that send_message broadcasts to all except sender."""
        from unittest.mock import MagicMock, patch

        ws1 = AsyncMock()
        ws2 = AsyncMock()
        ws3 = AsyncMock()

        manager.active_connections = {
            "client1": _entry(ws1),
            "client2": _entry(ws2),
            "client3": _entry(ws3),
        }

        file = File(
            filepath="/buckets/test/test.txt", size=100, sha256sum="abc", permissions="-rw-r--r--"
        )
        event = Event(
            cid="client1", localpath="/buckets/test", bucket="test", name=EventName.added, src=file
        )

        mock_store = MagicMock()
        mock_acct = MagicMock()
        mock_acct.status = "active"
        mock_acct.role = "client"
        mock_acct.key_generation = 1
        mock_acct.key_expires_at = None
        mock_store.get_account.return_value = mock_acct
        mock_store.has_access.return_value = True

        with patch("hsync_server.api.connection_manager.get_auth_store", return_value=mock_store):
            await manager.send_message(event)

        # client1 should NOT receive the message
        ws1.send_json.assert_not_called()
        # client2 and client3 should receive the message
        ws2.send_json.assert_called_once()
        ws3.send_json.assert_called_once()

    @pytest.mark.asyncio
    async def test_slow_consumer_is_dropped(self, manager, monkeypatch):
        """A recipient that never drains the socket is dropped on send timeout."""
        import asyncio as _asyncio

        from hsync_server.api import connection_manager as cm

        monkeypatch.setattr(cm, "_WS_SEND_TIMEOUT_S", 0.05)

        async def never_returns(_payload):
            await _asyncio.sleep(60)

        slow = AsyncMock()
        slow.send_json.side_effect = never_returns
        slow.close = AsyncMock()

        manager.active_connections = {
            "sender": _entry(AsyncMock()),
            "slow": _entry(slow),
        }

        mock_store = MagicMock()
        mock_acct = MagicMock(status="active", role="client", key_generation=1, key_expires_at=None)
        mock_store.get_account.return_value = mock_acct
        mock_store.has_access.return_value = True

        file = File(
            filepath="/buckets/test/test.txt", size=100, sha256sum="abc", permissions="-rw-r--r--"
        )
        event = Event(
            cid="sender", localpath="/buckets/test", bucket="test", name=EventName.added, src=file
        )

        with patch("hsync_server.api.connection_manager.get_auth_store", return_value=mock_store):
            await manager.send_message(event)
            await _asyncio.sleep(0)

        assert "slow" not in manager.active_connections
        slow.send_json.assert_called_once()

    @pytest.mark.asyncio
    async def test_stale_key_generation_recipient_is_dropped(self, manager):
        """A rotated token stops receiving broadcasts before the socket closes."""
        ws = AsyncMock()
        manager.active_connections = {
            "sender": _entry(AsyncMock()),
            "stale": _entry(ws, gen=1),
        }

        mock_store = MagicMock()
        mock_acct = MagicMock(status="active", role="client", key_generation=2, key_expires_at=None)
        mock_store.get_account.return_value = mock_acct
        mock_store.has_access.return_value = True

        file = File(
            filepath="/buckets/test/test.txt", size=100, sha256sum="abc", permissions="-rw-r--r--"
        )
        event = Event(
            cid="sender", localpath="/buckets/test", bucket="test", name=EventName.added, src=file
        )

        with patch("hsync_server.api.connection_manager.get_auth_store", return_value=mock_store):
            await manager.send_message(event)

        assert "stale" not in manager.active_connections
        ws.send_json.assert_not_called()


class TestBucketConnectionManager:
    """Tests for BucketConnectionManager class."""

    @pytest.fixture
    def bucket_manager(self):
        """Create a BucketConnectionManager instance."""
        return BucketConnectionManager()

    def test_get_manager_creates_new(self, bucket_manager):
        """get_manager creates a new ConnectionManager for new bucket."""
        manager = bucket_manager.get_manager("bucket1")

        assert isinstance(manager, ConnectionManager)
        assert "bucket1" in bucket_manager.buckets

    def test_get_manager_returns_existing(self, bucket_manager):
        """get_manager returns existing ConnectionManager."""
        manager1 = bucket_manager.get_manager("bucket1")
        manager2 = bucket_manager.get_manager("bucket1")

        assert manager1 is manager2

    def test_get_manager_separate_buckets(self, bucket_manager):
        """Different buckets get different managers."""
        manager1 = bucket_manager.get_manager("bucket1")
        manager2 = bucket_manager.get_manager("bucket2")

        assert manager1 is not manager2


class TestConnectionSlots:
    """Tests for the DoS-protection connection slot accounting (2.10)."""

    @pytest.fixture
    def bucket_manager(self):
        """Create a fresh BucketConnectionManager instance."""
        return BucketConnectionManager()

    def test_acquire_and_release_balance(self, bucket_manager):
        """Acquiring then releasing a slot returns counters to zero."""
        assert bucket_manager.try_acquire_slot("1.2.3.4") is True
        assert bucket_manager._sessions._total == 1
        assert bucket_manager._sessions._per_key.count("1.2.3.4") == 1

        bucket_manager.release_slot("1.2.3.4")
        assert bucket_manager._sessions._total == 0
        assert bucket_manager._sessions._per_key.count("1.2.3.4") == 0

    def test_per_ip_limit_enforced(self, bucket_manager):
        """A single IP cannot exceed the per-IP cap."""
        with patch(
            "hsync_server.api.connection_manager.get_ws_max_connections_per_ip",
            return_value=2,
        ):
            assert bucket_manager.try_acquire_slot("1.2.3.4") is True
            assert bucket_manager.try_acquire_slot("1.2.3.4") is True
            # Third attempt from the same IP is rejected.
            assert bucket_manager.try_acquire_slot("1.2.3.4") is False
            # A different IP is still allowed.
            assert bucket_manager.try_acquire_slot("5.6.7.8") is True

    def test_global_limit_enforced(self, bucket_manager):
        """The global cap is enforced across distinct IPs."""
        with (
            patch(
                "hsync_server.api.connection_manager.get_ws_max_connections",
                return_value=2,
            ),
            patch(
                "hsync_server.api.connection_manager.get_ws_max_connections_per_ip",
                return_value=100,
            ),
        ):
            assert bucket_manager.try_acquire_slot("1.1.1.1") is True
            assert bucket_manager.try_acquire_slot("2.2.2.2") is True
            # Global cap reached even though per-IP cap is high.
            assert bucket_manager.try_acquire_slot("3.3.3.3") is False

    def test_release_unknown_ip_is_safe(self, bucket_manager):
        """Releasing an IP that was never acquired does not go negative."""
        bucket_manager.release_slot("9.9.9.9")
        assert bucket_manager._sessions._total == 0
        assert bucket_manager._sessions._per_key.count("9.9.9.9") == 0

    def test_slot_freed_allows_reacquire(self, bucket_manager):
        """Releasing a slot frees capacity for a new connection."""
        with patch(
            "hsync_server.api.connection_manager.get_ws_max_connections_per_ip",
            return_value=1,
        ):
            assert bucket_manager.try_acquire_slot("1.2.3.4") is True
            assert bucket_manager.try_acquire_slot("1.2.3.4") is False
            bucket_manager.release_slot("1.2.3.4")
            assert bucket_manager.try_acquire_slot("1.2.3.4") is True


class TestCidOwnership:
    """A member cannot reclaim another account's session CID."""

    @staticmethod
    def _ctx(account_id: str):
        from hsync_server.auth import AuthContext

        return AuthContext(id=account_id, name=account_id, role="client", key_generation=1)

    def test_a_cid_owned_by_another_account_is_refused(self):
        from hsync_server.api.events import _register_client

        manager = ConnectionManager()
        owner_socket = MagicMock()
        attacker_socket = MagicMock()

        assert _register_client(
            manager, "b", "shared-cid", owner_socket, self._ctx("acct1"), "127.0.0.1", "test-device"
        )
        assert not _register_client(
            manager,
            "b",
            "shared-cid",
            attacker_socket,
            self._ctx("acct2"),
            "127.0.0.1",
            "test-device",
        )

        entry = manager.active_connections["shared-cid"]
        assert entry.account_id == "acct1"
        assert entry.websocket is owner_socket

    async def test_a_registered_session_is_described_with_its_device_name(self):
        from hsync_server.api.events import _register_client

        manager = ConnectionManager()
        socket = MagicMock()
        assert manager.describe("cid") == "cid"
        assert _register_client(manager, "b", "cid", socket, self._ctx("a"), "127.0.0.1", "NAS")
        assert manager.active_connections["cid"].device_name == "NAS"
        assert manager.describe("cid") == 'cid, "NAS"'

        manager.disconnect("cid", socket)
        assert manager.describe("cid") == "cid"

    async def test_the_same_account_may_reclaim_its_cid(self):
        from hsync_server.api.events import _register_client

        manager = ConnectionManager()
        first, second = MagicMock(), MagicMock()

        assert _register_client(
            manager, "b", "cid", first, self._ctx("acct1"), "127.0.0.1", "test-device"
        )
        assert _register_client(
            manager, "b", "cid", second, self._ctx("acct1"), "127.0.0.1", "test-device"
        )
        await asyncio.sleep(0)

        assert manager.active_connections["cid"].websocket is second


class TestBackgroundCloses:
    """The fire-and-forget close path must never leak an unobserved failure."""

    async def test_a_failing_close_is_logged_and_released(self):
        from hsync_server.api import connection_manager as cm

        async def boom() -> None:
            raise RuntimeError("socket already gone")

        with patch.object(cm.log, "debug") as debug:
            cm.fire_and_forget(boom())
            for _ in range(5):
                await asyncio.sleep(0)

        assert not cm._CLOSE_TASKS
        messages = [str(call.args[0]) for call in debug.call_args_list]
        assert any("Background socket close failed" in m for m in messages)

    async def test_close_quietly_tolerates_a_broken_socket(self):
        from hsync_server.api.connection_manager import close_quietly

        websocket = AsyncMock()
        websocket.close = AsyncMock(side_effect=RuntimeError("already closed"))
        await close_quietly(websocket, 4000, "Replaced")
        websocket.close.assert_awaited_once_with(code=4000, reason="Replaced")

    async def test_account_close_schedules_the_quiet_close(self):
        websocket = AsyncMock()
        manager = ConnectionManager()
        manager.active_connections["cid"] = _entry(websocket, account_id="acct1")
        buckets = BucketConnectionManager()
        buckets.buckets["b"] = manager

        buckets.close_by_account("acct1")

        assert "cid" not in manager.active_connections
        for _ in range(5):
            await asyncio.sleep(0)
        websocket.close.assert_awaited_once_with(code=4003, reason="Authentication revoked")

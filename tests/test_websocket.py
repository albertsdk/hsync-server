"""
Tests for WebSocket events endpoint.
"""

from json import dumps, loads
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import WebSocket
from hsync_common.protocol.handshake import (
    PROTOCOL_VERSION_WS,
    Capability,
    build_ws_auth_error,
    build_ws_auth_ok,
    build_ws_auth_request,
)

from hsync_server.api.events import _event_paths_safe, bucket_manager, ws_events
from hsync_server.config import get_compression_enabled, get_delta_enabled
from hsync_server.constants import HSYNC_VERSION
from tests.conftest import TEST_TOKEN


class TestWebSocketPathParamValidation:
    """URL path parameters (bucket, cid) are validated right after accept."""

    @pytest.fixture
    def mock_websocket(self):
        ws = AsyncMock(spec=WebSocket)
        ws.accept = AsyncMock()
        ws.receive_text = AsyncMock()
        ws.send_json = AsyncMock()
        ws.close = AsyncMock()
        return ws

    @pytest.mark.asyncio
    async def test_invalid_bucket_rejected(self, mock_websocket):
        """A bucket segment like `..` (via %2e%2e) must never reach bucket_dir
        construction — it would escape the storage root."""
        await ws_events(mock_websocket, "..", "TestClientABCDEFGHIJK")

        mock_websocket.accept.assert_called_once()
        mock_websocket.close.assert_called_with(code=4000, reason="Invalid bucket name")

    @pytest.mark.asyncio
    async def test_invalid_cid_rejected(self, mock_websocket):
        await ws_events(mock_websocket, "testbucket", "bad cid!")

        mock_websocket.accept.assert_called_once()
        mock_websocket.close.assert_called_with(code=4000, reason="Invalid client ID")

    @pytest.mark.asyncio
    async def test_cid_with_trailing_newline_rejected(self, mock_websocket):
        await ws_events(mock_websocket, "testbucket", "client1\n")

        mock_websocket.close.assert_called_with(code=4000, reason="Invalid client ID")


class TestEventPathsSafe:
    """The WS wire-path gate validates *every* path key present in a payload."""

    def test_none_payload_is_safe(self):
        assert _event_paths_safe(None) is True

    def test_single_valid_key_accepted(self):
        assert _event_paths_safe({"filepath": "dir/file.txt"}) is True
        assert _event_paths_safe({"path": "dir"}) is True

    def test_both_keys_valid_accepted(self):
        assert _event_paths_safe({"filepath": "dir/file.txt", "path": "dir"}) is True

    def test_malicious_second_key_rejected(self):
        # `filepath` is valid, but the smuggled `path` must validate too.
        assert _event_paths_safe({"filepath": "ok.txt", "path": "../evil"}) is False
        assert _event_paths_safe({"path": "ok", "filepath": "..\\evil"}) is False

    def test_no_path_key_rejected(self):
        assert _event_paths_safe({"name": "x"}) is False

    def test_non_dict_payload_rejected(self):
        assert _event_paths_safe("string") is False


def _auth_frame(token: str) -> str:
    """Serialize a protocol-conformant WebSocket auth frame for tests."""
    return dumps(
        build_ws_auth_request(
            token=token, label="test-device", app_version=HSYNC_VERSION, capabilities=[]
        )
    )


def _expected_server_caps() -> set[Capability]:
    """The capability set the server advertises on auth success (ADR-0024)."""
    caps = {Capability.tombstones, Capability.vector_clocks, Capability.early_transfer}
    if get_compression_enabled():
        caps.add(Capability.compression)
    if get_delta_enabled():
        caps.add(Capability.delta)
    return caps


def _ensure_test_bucket(bucket: str = "testbucket") -> None:
    """Create *bucket* under the patched buckets path.

    The WS flow checks bucket existence after auth (4009 on miss), so
    success-path tests must create the directory first.
    """
    import os

    from hsync_server.config import get_buckets_path

    os.makedirs(os.path.join(get_buckets_path(), bucket), exist_ok=True)


class TestWebSocketAuthentication:
    """Tests for WebSocket authentication."""

    @pytest.fixture
    def mock_websocket(self):
        """Create a mock WebSocket."""
        ws = AsyncMock(spec=WebSocket)
        ws.accept = AsyncMock()
        ws.receive_text = AsyncMock()
        ws.send_json = AsyncMock()
        ws.close = AsyncMock()
        return ws

    @pytest.mark.asyncio
    async def test_auth_success(self, mock_websocket):
        """Successful authentication allows connection."""
        from fastapi import WebSocketDisconnect

        _ensure_test_bucket()
        mock_websocket.receive_text.side_effect = [
            _auth_frame(TEST_TOKEN),
            WebSocketDisconnect(),  # End the loop cleanly
        ]

        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        mock_websocket.accept.assert_called_once()
        # Presence broadcast guards only the JSON type; the real assertion is
        # that the auth-ok frame (among the frames sent) carries the protocol
        # version and the advertised capabilities.
        mock_websocket.send_json.assert_any_call(
            build_ws_auth_ok(app_version=HSYNC_VERSION, capabilities=_expected_server_caps())
        )

    @pytest.mark.asyncio
    async def test_auth_invalid_token(self, mock_websocket):
        """Invalid token closes connection with 4003."""
        mock_websocket.receive_text.return_value = _auth_frame("wrong-key")

        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        mock_websocket.close.assert_called_with(code=4003, reason="Invalid API key")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "label",
        [None, "", " NAS", "a" * 65, "NAS\nforged", 7, ["NAS"]],
        ids=["missing", "empty", "padded", "too-long", "newline", "number", "list"],
    )
    async def test_invalid_device_name_is_refused(self, mock_websocket, label):
        """A malformed device name answers ``invalid_label`` and closes 4000."""
        from hsync_server.api.connection_manager import bucket_manager

        _ensure_test_bucket()
        frame = loads(_auth_frame(TEST_TOKEN))
        if label is None:
            del frame["label"]
        else:
            frame["label"] = label
        mock_websocket.receive_text.return_value = dumps(frame)

        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        mock_websocket.send_json.assert_called_once_with(
            build_ws_auth_error(error="invalid_label", client_protocol_version=PROTOCOL_VERSION_WS)
        )
        mock_websocket.close.assert_called_once_with(code=4000, reason="Invalid device name")
        assert bucket_manager.connections() == []

    @pytest.mark.asyncio
    async def test_device_name_is_checked_after_token_and_protocol(self, mock_websocket):
        """An invalid name never masks an invalid token or a protocol mismatch."""
        frame = loads(_auth_frame("wrong-key"))
        frame["label"] = ""
        mock_websocket.receive_text.return_value = dumps(frame)
        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")
        mock_websocket.close.assert_called_once_with(code=4003, reason="Invalid API key")

        mock_websocket.close.reset_mock()
        frame.update(token=TEST_TOKEN, protocol_version="ws/other")
        mock_websocket.receive_text.return_value = dumps(frame)
        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")
        mock_websocket.close.assert_called_once_with(code=4002, reason="Protocol incompatible")

    @pytest.mark.asyncio
    async def test_auth_timeout_closes_connection(self, mock_websocket):
        """A client that never sends auth is dropped after the auth timeout (2.10)."""
        import asyncio

        async def _never_returns(*args, **kwargs):
            await asyncio.sleep(1)
            return _auth_frame("x")

        mock_websocket.receive_text.side_effect = _never_returns

        with patch("hsync_server.api.events.get_ws_auth_timeout", return_value=0.01):
            await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        mock_websocket.accept.assert_called_once()
        mock_websocket.close.assert_called_with(code=4008, reason="Authentication timeout")

    @pytest.mark.asyncio
    async def test_connection_limit_rejected(self, mock_websocket):
        """When the connection cap is reached the socket is closed with 1013 (2.10).

        The slot is reserved only after authentication, so the handshake must
        succeed before the per-IP cap is consulted.
        """
        _ensure_test_bucket()
        mock_websocket.receive_text.return_value = _auth_frame(TEST_TOKEN)
        with patch(
            "hsync_server.api.events.bucket_manager.try_acquire_slot",
            return_value=False,
        ):
            await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        mock_websocket.accept.assert_called_once()
        mock_websocket.close.assert_called_with(code=1013, reason="Connection limit reached")

    @pytest.mark.asyncio
    async def test_exhausted_verification_budget_closes_1013(self, mock_websocket, monkeypatch):
        """A failure from a network that spent its budget closes 1013."""
        import hsync_server.auth as auth_module
        from hsync_server.rate_limiter import AuthAttemptLimiter

        limiter = AuthAttemptLimiter("1/minute")
        monkeypatch.setattr(auth_module, "auth_attempt_limiter", limiter)
        mock_websocket.client = None  # no peer address: keyed as "unknown"
        mock_websocket.headers = {}
        limiter.charge("unknown")
        mock_websocket.receive_text.return_value = _auth_frame("hs_bad")

        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        mock_websocket.close.assert_called_with(code=1013, reason="Try again later")

    @pytest.mark.asyncio
    async def test_pending_handshake_cap_closes_1013(self, mock_websocket):
        """One network cannot hold more unauthenticated sockets than the per-IP cap."""
        with patch(
            "hsync_server.api.events.bucket_manager.try_acquire_handshake",
            return_value=False,
        ):
            await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        mock_websocket.receive_text.assert_not_called()
        mock_websocket.close.assert_called_with(code=1013, reason="Too many pending handshakes")

    @pytest.mark.asyncio
    async def test_handshake_slot_is_released_after_authentication(self, mock_websocket):
        from hsync_server.api.connection_manager import bucket_manager

        mock_websocket.receive_text.return_value = _auth_frame("wrong-key")
        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        assert bucket_manager._handshakes._total == 0

    @pytest.mark.asyncio
    async def test_auth_invalid_message_type(self, mock_websocket):
        """Invalid auth message type closes connection with 4001."""
        mock_websocket.receive_text.return_value = '{"type": "not-auth", "token": "key"}'

        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        mock_websocket.close.assert_called_with(code=4001, reason="Invalid auth message")

    @pytest.mark.asyncio
    async def test_auth_malformed_json(self, mock_websocket):
        """Malformed JSON during auth closes connection."""
        mock_websocket.receive_text.return_value = "not valid json"

        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        mock_websocket.close.assert_called()


class TestWebSocketEvents:
    """Tests for WebSocket event processing."""

    @pytest.fixture
    def mock_websocket(self):
        """Create a mock WebSocket."""
        ws = AsyncMock(spec=WebSocket)
        ws.accept = AsyncMock()
        ws.receive_text = AsyncMock()
        ws.send_json = AsyncMock()
        ws.close = AsyncMock()
        return ws

    @pytest.fixture
    def auth_then_event(self):
        """Helper to create auth + event sequence."""

        def _create(event_json):
            from fastapi import WebSocketDisconnect

            return [_auth_frame(TEST_TOKEN), event_json, WebSocketDisconnect()]

        return _create

    @pytest.mark.asyncio
    async def test_invalid_event_name_ignored(self, mock_websocket, auth_then_event):
        """Invalid event names are ignored."""
        from fastapi import WebSocketDisconnect

        _ensure_test_bucket()
        mock_websocket.receive_text.side_effect = [
            _auth_frame(TEST_TOKEN),
            '{"name": "invalid_event", "src": {}}',
            WebSocketDisconnect(),
        ]

        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        # Connection accepted and authenticated
        mock_websocket.accept.assert_called_once()
        mock_websocket.send_json.assert_any_call(
            build_ws_auth_ok(app_version=HSYNC_VERSION, capabilities=_expected_server_caps())
        )
        # Invalid event should not close the connection
        mock_websocket.close.assert_not_called()

    @pytest.mark.asyncio
    async def test_malformed_event_json_ignored(self, mock_websocket):
        """Malformed event JSON is ignored."""
        from fastapi import WebSocketDisconnect

        _ensure_test_bucket()
        mock_websocket.receive_text.side_effect = [
            _auth_frame(TEST_TOKEN),
            "not valid json",
            WebSocketDisconnect(),
        ]

        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        # Connection accepted and authenticated
        mock_websocket.accept.assert_called_once()
        mock_websocket.send_json.assert_any_call(
            build_ws_auth_ok(app_version=HSYNC_VERSION, capabilities=_expected_server_caps())
        )
        # Malformed JSON should not close the connection
        mock_websocket.close.assert_not_called()

    @pytest.mark.asyncio
    async def test_client_disconnect_cleanup(self, mock_websocket):
        """Client disconnect removes from active connections."""
        from fastapi import WebSocketDisconnect

        _ensure_test_bucket()
        mock_websocket.receive_text.side_effect = [
            _auth_frame(TEST_TOKEN),
            WebSocketDisconnect(),
        ]

        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        # Client should be removed from connections
        manager = bucket_manager.get_manager("testbucket")
        assert "TestClientABCDEFGHIJK" not in manager.active_connections

    @pytest.mark.asyncio
    async def test_added_event_dispatched(self, mock_websocket, tmp_path):
        """Added event is dispatched to handler."""
        import os

        from fastapi import WebSocketDisconnect

        bucket_dir = str(tmp_path / "buckets" / "testbucket")
        os.makedirs(bucket_dir, exist_ok=True)

        mock_websocket.receive_text.side_effect = [
            _auth_frame(TEST_TOKEN),
            '{"name": "added", "src": {"path": "newdir", "permissions": "755"}}',
            WebSocketDisconnect(),
        ]

        with patch(
            "hsync_server.api.events.get_buckets_path",
            return_value=str(tmp_path / "buckets"),
        ):
            await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        # Directory should be created
        assert os.path.exists(f"{bucket_dir}/newdir")

    @pytest.mark.asyncio
    async def test_modified_event_dispatched(self, mock_websocket, tmp_path):
        """Modified event is dispatched to handler."""
        import os

        from fastapi import WebSocketDisconnect

        bucket_dir = str(tmp_path / "buckets" / "testbucket")
        target_dir = f"{bucket_dir}/existingdir"
        os.makedirs(target_dir, exist_ok=True)

        mock_websocket.receive_text.side_effect = [
            _auth_frame(TEST_TOKEN),
            '{"name": "modified", "src": {"path": "existingdir", "permissions": "700"}}',
            WebSocketDisconnect(),
        ]

        with patch(
            "hsync_server.api.events.get_buckets_path",
            return_value=str(tmp_path / "buckets"),
        ):
            await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        import stat

        assert os.path.isdir(target_dir)
        assert stat.S_IMODE(os.stat(target_dir).st_mode) == 0o700

    @pytest.mark.asyncio
    async def test_deleted_event_dispatched(self, mock_websocket, tmp_path):
        """Deleted event is dispatched to handler."""
        import os

        from fastapi import WebSocketDisconnect

        bucket_dir = str(tmp_path / "buckets" / "testbucket")
        target_dir = f"{bucket_dir}/todelete"
        os.makedirs(target_dir, exist_ok=True)

        mock_websocket.receive_text.side_effect = [
            _auth_frame(TEST_TOKEN),
            '{"name": "deleted", "src": {"path": "todelete", "permissions": "755", "files": []}}',
            WebSocketDisconnect(),
        ]

        with patch(
            "hsync_server.api.events.get_buckets_path",
            return_value=str(tmp_path / "buckets"),
        ):
            await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        # Directory should be deleted
        assert not os.path.exists(target_dir)

    @pytest.mark.asyncio
    async def test_renamed_event_dispatched(self, mock_websocket, tmp_path):
        """Renamed event is dispatched to handler."""
        import os

        from fastapi import WebSocketDisconnect

        bucket_dir = str(tmp_path / "buckets" / "testbucket")
        src_dir = f"{bucket_dir}/olddir"
        os.makedirs(src_dir, exist_ok=True)

        mock_websocket.receive_text.side_effect = [
            _auth_frame(TEST_TOKEN),
            '{"name": "renamed", "src": {"path": "olddir", "permissions": "755"}, "dst": {"path": "newdir", "permissions": "755"}}',
            WebSocketDisconnect(),
        ]

        with patch(
            "hsync_server.api.events.get_buckets_path",
            return_value=str(tmp_path / "buckets"),
        ):
            await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        # Directory should be renamed
        assert not os.path.exists(src_dir)
        assert os.path.exists(f"{bucket_dir}/newdir")

    @pytest.mark.asyncio
    async def test_symlink_event_dispatched(self, mock_websocket, tmp_path):
        """Symlink event is dispatched to handler."""
        import os
        from pathlib import Path

        from fastapi import WebSocketDisconnect

        bucket_dir = str(tmp_path / "buckets" / "testbucket")
        os.makedirs(bucket_dir, exist_ok=True)
        target_file = f"{bucket_dir}/target.txt"
        Path(target_file).write_text("content")

        mock_websocket.receive_text.side_effect = [
            _auth_frame(TEST_TOKEN),
            '{"name": "symlink", "src": {"type": "symlink", "filepath": "link", "target": "target.txt"}}',
            WebSocketDisconnect(),
        ]

        with patch(
            "hsync_server.api.events.get_buckets_path",
            return_value=str(tmp_path / "buckets"),
        ):
            await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        # Symlink should be created
        assert os.path.islink(f"{bucket_dir}/link")

    @pytest.mark.asyncio
    async def test_exception_during_event_processing(self, mock_websocket, tmp_path):
        """Exception during event processing is logged but doesn't crash.

        The storage root is redirected to a temp dir (like every sibling
        test): writing to the repository's real ``buckets/`` tree would leak
        side effects between runs.
        """
        import os

        from fastapi import WebSocketDisconnect

        os.makedirs(tmp_path / "buckets" / "testbucket", exist_ok=True)

        mock_websocket.receive_text.side_effect = [
            _auth_frame(TEST_TOKEN),
            '{"name": "added", "src": {"path": "test", "permissions": "invalid"}}',
            WebSocketDisconnect(),
        ]

        with patch(
            "hsync_server.api.events.get_buckets_path",
            return_value=str(tmp_path / "buckets"),
        ):
            await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        # Connection was accepted and authenticated before the event
        mock_websocket.accept.assert_called_once()
        mock_websocket.send_json.assert_any_call(
            build_ws_auth_ok(app_version=HSYNC_VERSION, capabilities=_expected_server_caps())
        )
        # Exception during processing should not close the connection
        mock_websocket.close.assert_not_called()

    @pytest.mark.asyncio
    async def test_client_disconnect_with_error(self, mock_websocket):
        """Client disconnect with error is handled."""
        _ensure_test_bucket()
        mock_websocket.receive_text.side_effect = [
            _auth_frame(TEST_TOKEN),
            Exception("Connection error"),
        ]

        await ws_events(mock_websocket, "testbucket", "TestClientABCDEFGHIJK")

        mock_websocket.close.assert_called()


class TestFrameBudget:
    """The message budget is consumed before any parsing, and frames are not logged."""

    @staticmethod
    def _ctx():
        from hsync_server.auth import AuthContext

        return AuthContext(id="acct", name="acct", role="client", key_generation=1)

    @pytest.mark.asyncio
    async def test_a_malformed_frame_consumes_the_message_budget(self):
        from unittest.mock import MagicMock

        from hsync_server.api.events import _process_one_message
        from hsync_server.rate_limiter import TokenBucket

        bucket = TokenBucket(rate=0.0, burst=1)

        assert await _process_one_message(
            "not json", bucket, "cid", "bucket", MagicMock(), self._ctx()
        )
        assert bucket.tokens < 1

    @pytest.mark.asyncio
    async def test_a_frame_is_not_parsed_once_the_budget_is_spent(self):
        from unittest.mock import MagicMock

        from hsync_server.api.events import _process_one_message
        from hsync_server.rate_limiter import TokenBucket

        bucket = TokenBucket(rate=0.0, burst=1)
        await _process_one_message("not json", bucket, "cid", "bucket", MagicMock(), self._ctx())

        with (
            patch("hsync_server.api.events.loads") as parse,
            patch("asyncio.sleep", side_effect=TimeoutError("waiting")),
        ):
            with pytest.raises(TimeoutError):
                await _process_one_message(
                    "still not json", bucket, "cid", "bucket", MagicMock(), self._ctx()
                )
            parse.assert_not_called()

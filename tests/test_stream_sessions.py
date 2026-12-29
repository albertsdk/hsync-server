# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Early-transfer sessions of the server (ADR-0070)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import zstandard as zstd
from fastapi import FastAPI
from hsync_common.constants import PARTIAL_DOWNLOAD_SUFFIX
from hsync_common.deletions import begin_tree_delete, end_tree_delete
from hsync_common.protocol.stream_sessions import STREAM_BLOCK_SIZE
from hsync_common.stream_store import is_stream_staging
from httpx import ASGITransport, AsyncClient, Response
from slowapi.errors import RateLimitExceeded

from hsync_server import stream_sessions as sessions_module
from hsync_server.api.connection_manager import ConnectionEntry, bucket_manager
from hsync_server.api.events import _announce_open_sessions
from hsync_server.auth import AuthContext
from hsync_server.auth_store import get_auth_store
from hsync_server.exceptions import StorageQuotaExceededError
from hsync_server.main import _LARGE_BODY_SUFFIXES
from hsync_server.middleware import MaxRequestSizeMiddleware, carries_transfer_payload
from hsync_server.rate_limiter import limiter
from hsync_server.stream_sessions import (
    MAX_CONCURRENT_READS,
    remove_leftover_staging,
    session_frames_sent,
    stream_reads,
    stream_sessions,
)

BUCKET = "media"
BASE = f"/api/v1/buckets/{BUCKET}/files/streams"
CID = "TestClientX1234567890"
BLOCK = STREAM_BLOCK_SIZE

pytestmark = pytest.mark.anyio


@pytest.fixture
def root(temp_buckets_dir: str) -> Path:
    path = Path(temp_buckets_dir) / BUCKET
    path.mkdir()
    return path


def _staging(root: Path) -> list[Path]:
    return [entry for entry in root.iterdir() if is_stream_staging(entry.name)]


async def _open(client: AsyncClient, path: str = "clips/film.mkv") -> str:
    # The fixtures run on another loop than the test.
    sessions_module.bind_event_loop(asyncio.get_running_loop())
    response = await client.post(BASE, params={"cid": CID}, json={"path": path})
    assert response.status_code == 201, response.text
    return response.json()["stream_id"]


async def _write(client: AsyncClient, stream: str, offset: int, data: bytes, **kw: Any) -> Response:
    params = {"cid": CID, "offset": offset, "size": kw.pop("size", len(data)), **kw}
    return await client.put(f"{BASE}/{stream}/blocks", params=params, content=data)


async def _commit(
    client: AsyncClient, stream: str, data: bytes, path: str = "clips/film.mkv", **extra: Any
) -> Response:
    body = {"path": path, "size": len(data), "sha256sum": hashlib.sha256(data).hexdigest()}
    body["vclock"] = json.dumps({CID: 1})
    return await client.post(f"{BASE}/{stream}/commit", params={"cid": CID}, json=body | extra)


class TestPublish:
    async def test_the_file_appears_only_with_the_commit(self, client, root):
        data = b"a" * BLOCK + b"tail"
        stream = await _open(client)
        assert (await _write(client, stream, 0, data[:BLOCK])).json() == {"received": BLOCK}
        # Neither the file nor its new parent directory exists for the peers yet.
        assert not (root / "clips").exists()
        assert (await client.get(f"/api/v1/buckets/{BUCKET}/files")).json() == []

        assert (await _write(client, stream, BLOCK, b"tail")).status_code == 200
        response = await _commit(client, stream, data)

        assert response.status_code == 201, response.text
        assert response.json()["file"].endswith("clips/film.mkv")
        assert (root / "clips/film.mkv").read_bytes() == data
        assert _staging(root) == []
        assert len(stream_sessions()) == 0

    async def test_a_compressed_body_is_stored_decoded(self, client, root):
        data = b"z" * BLOCK
        stream = await _open(client)
        frame = zstd.ZstdCompressor().compress(data)
        response = await _write(client, stream, 0, frame, size=len(data), compressed=True)
        assert response.json() == {"received": BLOCK}
        assert (await _commit(client, stream, data)).status_code == 201
        assert (root / "clips/film.mkv").read_bytes() == data

    async def test_a_rewritten_block_replaces_the_first_copy(self, client, root):
        stream = await _open(client)
        await _write(client, stream, 0, b"0" * BLOCK)
        await _write(client, stream, BLOCK, b"rest")
        await _write(client, stream, 0, b"1" * BLOCK)
        data = b"1" * BLOCK + b"rest"
        assert (await _commit(client, stream, data)).status_code == 201
        assert (root / "clips/film.mkv").read_bytes() == data

    async def test_a_commit_may_use_a_new_name(self, client, root):
        stream = await _open(client, "film.mkv.tmp")
        await _write(client, stream, 0, b"data")
        assert (await _commit(client, stream, b"data", path="film.mkv")).status_code == 201
        assert (root / "film.mkv").read_bytes() == b"data"
        assert not (root / "film.mkv.tmp").exists()


class TestRefusedCommit:
    @pytest.mark.parametrize("extra", [{"sha256sum": "0" * 64}, {"size": 99}])
    async def test_wrong_content_publishes_nothing(self, client, root, extra):
        stream = await _open(client)
        await _write(client, stream, 0, b"data")
        assert (await _commit(client, stream, b"data", **extra)).status_code == 400
        assert list(root.iterdir()) == []
        # The session is over: the sender uploads the file in the ordinary way.
        assert (await _commit(client, stream, b"data")).status_code == 404

    async def test_a_directory_that_was_there_already_stays(self, client, root):
        (root / "clips").mkdir()
        stream = await _open(client, "clips/new/film.mkv")
        await _write(client, stream, 0, b"data")
        refused = await _commit(client, stream, b"data", path="clips/new/film.mkv", size=99)
        assert refused.status_code == 400
        assert [str(p.relative_to(root)) for p in root.rglob("*")] == ["clips"]

    async def test_an_existing_destination_is_never_replaced(self, client, root):
        stream = await _open(client)
        await _write(client, stream, 0, b"data")
        (root / "clips").mkdir()
        (root / "clips/film.mkv").write_bytes(b"someone else's")
        assert (await _commit(client, stream, b"data")).status_code == 409
        assert [entry.name for entry in (root / "clips").iterdir()] == ["film.mkv"]
        assert (root / "clips/film.mkv").read_bytes() == b"someone else's"
        assert _staging(root) == []

    async def test_a_deletion_during_the_session_wins(self, client, root):
        stream = await _open(client, "film.mkv")
        await _write(client, stream, 0, b"data")
        (root / "film.mkv").write_bytes(b"short-lived")
        deleted = await client.request(
            "DELETE",
            f"/api/v1/buckets/{BUCKET}/files",
            data={"filename": "film.mkv", "cid": "TestClientY1234567890"},
        )
        assert deleted.status_code == 200, deleted.text
        assert (await _commit(client, stream, b"data", path="film.mkv")).status_code == 409
        assert not (root / "film.mkv").exists()

    async def test_a_tree_being_deleted_is_closed(self, client, root):
        stream = await _open(client)
        await _write(client, stream, 0, b"data")
        begin_tree_delete(str(root / "clips"))
        try:
            assert (await _commit(client, stream, b"data")).status_code == 409
            refused = await client.post(BASE, params={"cid": CID}, json={"path": "clips/b.mkv"})
            assert refused.status_code == 409
        finally:
            end_tree_delete(str(root / "clips"))
        assert list(root.iterdir()) == []


class TestOpen:
    @pytest.mark.parametrize(
        "path",
        ["../evil.bin", "/etc/evil.bin", "a/../../evil", f"x{PARTIAL_DOWNLOAD_SUFFIX}", "a:b"],
    )
    async def test_unsafe_names_are_refused(self, client, root, path):
        response = await client.post(BASE, params={"cid": CID}, json={"path": path})
        assert response.status_code in {400, 422}
        assert list(root.iterdir()) == []

    async def test_a_file_already_present_is_refused(self, client, root):
        (root / "film.mkv").write_bytes(b"x")
        response = await client.post(BASE, params={"cid": CID}, json={"path": "film.mkv"})
        assert response.status_code == 409

    async def test_too_many_sessions_are_deferred(self, client, root):
        for number in range(sessions_module.MAX_SESSIONS_PER_ACCOUNT):
            await _open(client, f"{number}.mkv")
        response = await client.post(BASE, params={"cid": CID}, json={"path": "last.mkv"})
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) > 0


class TestWrites:
    async def test_a_gap_is_refused(self, client, root):
        stream = await _open(client)
        assert (await _write(client, stream, BLOCK, b"data")).status_code == 400

    async def test_a_body_longer_than_declared_is_refused(self, client, root):
        stream = await _open(client)
        assert (await _write(client, stream, 0, b"data", size=2)).status_code == 400
        progress = await client.get(f"{BASE}/{stream}", params={"cid": CID})
        assert progress.json() == {"received": 0}

    async def test_the_size_limit_holds_on_every_write(self, client, root, monkeypatch):
        monkeypatch.setattr("hsync_server.api.files.streams.get_max_upload_size", lambda: BLOCK)
        stream = await _open(client)
        assert (await _write(client, stream, 0, b"a" * BLOCK)).status_code == 200
        assert (await _write(client, stream, BLOCK, b"b")).status_code == 400

    async def test_a_removed_bucket_ends_the_session(self, client, root):
        stream = await _open(client)
        _staging(root)[0].unlink()
        assert (await _write(client, stream, 0, b"data")).status_code == 404

    async def test_discard_leaves_nothing(self, client, root):
        stream = await _open(client)
        await _write(client, stream, 0, b"data")
        response = await client.delete(f"{BASE}/{stream}", params={"cid": CID})
        assert response.status_code == 200
        assert list(root.iterdir()) == []

    async def test_block_bodies_are_transfers_for_the_middleware(self):
        scope = {"type": "http", "path": f"{BASE}/abc/blocks", "headers": []}
        assert carries_transfer_payload(scope, _LARGE_BODY_SUFFIXES)
        assert not carries_transfer_payload(scope | {"path": f"{BASE}/abc"}, _LARGE_BODY_SUFFIXES)


class TestAccounts:
    @staticmethod
    def _tenant(app: FastAPI, name: str) -> tuple[Any, AsyncClient]:
        account, token = get_auth_store().create_account(name)
        return account, AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        )

    async def test_a_session_belongs_to_the_account_that_opened_it(self, client, test_app, root):
        account, tenant = self._tenant(test_app, "alice")
        get_auth_store().set_owner_on_create(BUCKET, account)
        stream = await _open(client)
        async with tenant:
            assert (await _write(tenant, stream, 0, b"data")).status_code == 404
            assert (await _commit(tenant, stream, b"")).status_code == 404
            response = await tenant.delete(f"{BASE}/{stream}", params={"cid": CID})
            assert response.status_code == 404
        assert len(stream_sessions()) == 1

    async def test_staged_bytes_count_towards_the_quota(self, client, test_app, root, monkeypatch):
        monkeypatch.setattr("hsync_server.storage_quota.get_max_storage_per_account", lambda: 100)
        account, tenant = self._tenant(test_app, "bob")
        get_auth_store().set_owner_on_create(BUCKET, account)
        async with tenant:
            first = await _open(tenant, "a.mkv")
            second = await _open(tenant, "b.mkv")
            assert (await _write(tenant, first, 0, b"x" * 60)).status_code == 200
            assert (await _write(tenant, second, 0, b"x" * 60)).status_code == 403
            # Its own staged bytes are not charged twice at the commit.
            assert (await _commit(tenant, first, b"x" * 60, path="a.mkv")).status_code == 201


async def test_startup_removes_only_session_staging(temp_buckets_dir, root):
    (root / f".hsync-stream-dead{PARTIAL_DOWNLOAD_SUFFIX}").write_bytes(b"x")
    (root / f"resumable.bin{PARTIAL_DOWNLOAD_SUFFIX}").write_bytes(b"x")
    remove_leftover_staging(temp_buckets_dir)
    assert [entry.name for entry in root.iterdir()] == [f"resumable.bin{PARTIAL_DOWNLOAD_SUFFIX}"]


READS = f"/api/v1/buckets/{BUCKET}/files/stream-reads"
READER = "TestClientR1234567890"
WITHOUT_OPTION = "TestClientO1234567890"


@pytest.fixture
def sockets(root: Path) -> Iterator[dict[str, AsyncMock]]:
    """Connected devices: a reader, the sender and one without the option."""
    account = next(a for a in get_auth_store().list_accounts() if a.role == "admin")
    ctx = AuthContext(account.id, account.name, account.role, account.key_generation)
    manager = bucket_manager.get_manager(BUCKET)
    connected = {cid: AsyncMock() for cid in (READER, CID, WITHOUT_OPTION)}
    for cid, socket in connected.items():
        manager.active_connections[cid] = ConnectionEntry(
            websocket=socket,
            ctx=ctx,
            bucket=BUCKET,
            device_name=cid,
            address="",
            connected_at=0.0,
            reads_early=cid != WITHOUT_OPTION,
        )
    yield connected
    bucket_manager.buckets.pop(BUCKET, None)


def _frames(socket: AsyncMock) -> list[dict[str, Any]]:
    return [call.args[0] for call in socket.send_json.await_args_list]


class TestEarlyReads:
    async def test_a_reader_copies_the_blocks_and_gets_the_manifest(self, client, sockets):
        data = b"a" * BLOCK + b"tail"
        stream = await _open(client)
        await session_frames_sent(BUCKET)
        (opened,) = _frames(sockets[READER])
        assert opened["type"] == "stream_open" and opened["path"] == "clips/film.mkv"
        read = f"{READS}/{opened['read_id']}"

        assert (await client.get(f"{read}/blocks", params={"offset": 0})).status_code == 204
        await _write(client, stream, 0, data[:BLOCK])
        response = await client.get(f"{read}/blocks", params={"offset": 0})
        assert (response.status_code, response.content) == (200, data[:BLOCK])
        assert (await client.get(f"{read}/manifest")).status_code == 409

        await _write(client, stream, BLOCK, b"tail")
        assert (await _commit(client, stream, data)).status_code == 201
        manifest = (await client.get(f"{read}/manifest")).json()
        assert manifest["sha256sum"] == hashlib.sha256(data).hexdigest()
        assert manifest["blocks"] == [
            hashlib.sha256(part).hexdigest() for part in (data[:BLOCK], b"tail")
        ]
        # The reader finds the manifest when the ordinary event arrives.
        closed, event = _frames(sockets[READER])[-2:]
        assert closed["type"] == "stream_closed" and closed["outcome"] == "committed"
        assert event["name"] == "added"

    async def test_only_devices_that_opted_in_are_told(self, client, sockets):
        stream = await _open(client)
        await _write(client, stream, 0, b"a" * BLOCK)
        await client.delete(f"{BASE}/{stream}", params={"cid": CID})
        await session_frames_sent(BUCKET)
        frames = _frames(sockets[READER])
        assert frames[0]["type"] == "stream_open"
        assert frames[-1] == {
            "type": "stream_closed",
            "read_id": frames[0]["read_id"],
            "outcome": "discarded",
        }
        assert stream not in json.dumps(frames)
        assert _frames(sockets[CID]) == _frames(sockets[WITHOUT_OPTION]) == []

    async def test_a_refused_commit_is_announced_as_discarded(self, client, sockets):
        stream = await _open(client)
        await _write(client, stream, 0, b"a" * BLOCK)
        assert (await _commit(client, stream, b"b" * BLOCK)).status_code == 400
        await session_frames_sent(BUCKET)
        assert _frames(sockets[READER])[-1]["outcome"] == "discarded"

    async def test_a_read_id_does_not_open_the_write_side(self, client, sockets):
        await _open(client)
        await session_frames_sent(BUCKET)
        read_id = _frames(sockets[READER])[0]["read_id"]
        assert (await _write(client, read_id, 0, b"x" * BLOCK)).status_code == 404
        assert (await _commit(client, read_id, b"")).status_code == 404
        assert (await client.delete(f"{BASE}/{read_id}", params={"cid": CID})).status_code == 404

    async def test_unknown_sessions_and_offsets_are_refused(self, client, sockets):
        await _open(client)
        await session_frames_sent(BUCKET)
        read_id = _frames(sockets[READER])[0]["read_id"]
        for url in (f"{READS}/{'0' * 32}/blocks?offset=0", f"{READS}/{'0' * 32}/manifest"):
            assert (await client.get(url)).status_code == 404
        assert (await client.get(f"{READS}/{read_id}/blocks?offset=1")).status_code == 400

    async def test_reads_are_limited_apart_from_downloads(self, client, sockets):
        stream = await _open(client)
        await _write(client, stream, 0, b"a" * BLOCK)
        await session_frames_sent(BUCKET)
        blocks = f"{READS}/{_frames(sockets[READER])[0]['read_id']}/blocks"
        reads = stream_reads()
        for _ in range(MAX_CONCURRENT_READS):
            reads.acquire_slot()
        try:
            refused = await client.get(blocks, params={"offset": 0})
        finally:
            for _ in range(MAX_CONCURRENT_READS):
                reads.release_slot()
        assert refused.status_code == 503 and refused.headers["Retry-After"] == "1"
        # Every answer, empty or refused ones included, returns its slot.
        for offset in [0, BLOCK, 1] * MAX_CONCURRENT_READS:
            await client.get(blocks, params={"offset": offset})
        assert (await client.get(blocks, params={"offset": 0})).status_code == 200

    async def test_reading_needs_authentication(self, client, client_no_auth, sockets):
        await _open(client)
        await session_frames_sent(BUCKET)
        read_id = _frames(sockets[READER])[0]["read_id"]
        response = await client_no_auth.get(f"{READS}/{read_id}/blocks?offset=0")
        assert response.status_code in (401, 403)

    async def test_a_device_that_connects_later_is_told(self, client, root):
        stream = await _open(client)
        await _write(client, stream, 0, b"a" * BLOCK)
        reader, other = AsyncMock(), AsyncMock()
        await _announce_open_sessions(reader, BUCKET, READER, reads_early=True)
        await _announce_open_sessions(other, BUCKET, READER, reads_early=False)
        (frame,) = _frames(reader)
        assert frame["type"] == "stream_open" and frame["available"] == BLOCK
        assert _frames(other) == []


async def test_a_path_that_is_not_canonical_is_refused(client, root):
    response = await client.post(BASE, params={"cid": CID}, json={"path": "a//b"})
    assert response.status_code == 400


UPLOAD = f"/api/v1/buckets/{BUCKET}/files"


async def _upload(client, data: bytes, between=None, *, lose_after: int | None = None, **fields):
    """Send an ordinary upload in block-sized pieces, awaiting *between* after each."""
    sessions_module.bind_event_loop(asyncio.get_running_loop())
    values = {
        "cid": CID,
        "path": "clips",
        "size": str(len(data)),
        "sha256sum": hashlib.sha256(data).hexdigest(),
    } | fields
    head = "".join(
        f'--xx\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
        for name, value in values.items()
    )
    head += '--xx\r\nContent-Disposition: form-data; name="file"; filename="film.mkv"\r\n\r\n'

    async def body():
        yield head.encode()
        for start in range(0, len(data), BLOCK):
            if lose_after == start:
                raise ConnectionResetError("the sender left")
            yield data[start : start + BLOCK]
            if between is not None:
                await between(start + BLOCK)
        yield b"\r\n--xx--\r\n"

    return await client.post(
        UPLOAD, content=body(), headers={"Content-Type": "multipart/form-data; boundary=xx"}
    )


class TestSharedUploads:
    """Devices read an ordinary upload while it arrives (ADR-0071)."""

    @pytest.fixture(autouse=True)
    def _small_files_count(self, monkeypatch):
        monkeypatch.setattr("hsync_common.stream_reads.UPLOAD_MIN_SIZE", BLOCK)
        yield
        stream_reads().reset()

    async def test_the_blocks_are_readable_before_the_upload_ends(self, client, root, sockets):
        data = b"a" * BLOCK + b"b" * BLOCK + b"tail"
        copied = []

        async def read(sent: int) -> None:
            await session_frames_sent(BUCKET)
            (opened, *_) = _frames(sockets[READER])
            assert opened["size"] == len(data) and opened["path"] == "clips/film.mkv"
            url = f"{READS}/{opened['read_id']}"
            assert (await client.get(f"{url}/manifest")).status_code == 409
            offset = sum(map(len, copied))
            response = await client.get(f"{url}/blocks", params={"offset": offset})
            copied.append(response.content)
            assert not (root / "clips/film.mkv").exists()

        response = await _upload(client, data, read)

        assert response.status_code == 201, response.text
        assert b"".join(copied) == data[: 2 * BLOCK]
        assert (root / "clips/film.mkv").read_bytes() == data
        frames = _frames(sockets[READER])
        url = f"{READS}/{frames[0]['read_id']}/manifest"
        assert (await client.get(url)).json()["blocks"] == [
            hashlib.sha256(data[start : start + BLOCK]).hexdigest()
            for start in range(0, len(data), BLOCK)
        ]
        # The reader finds the manifest when the ordinary event arrives.
        assert frames[-2]["outcome"] == "committed" and frames[-1]["name"] == "added"
        assert _frames(sockets[CID]) == [] and len(_frames(sockets[WITHOUT_OPTION])) == 1

    async def test_a_refused_upload_ends_the_copies(self, client, root, sockets):
        response = await _upload(client, b"a" * BLOCK, sha256sum="0" * 64)
        assert response.status_code == 400
        await session_frames_sent(BUCKET)
        assert _frames(sockets[READER])[-1]["outcome"] == "discarded"
        assert not (root / "clips/film.mkv").exists()

    async def test_a_repeated_upload_keeps_its_readers(self, client, root, sockets):
        data = b"a" * BLOCK + b"b" * BLOCK
        assert (await _upload(client, data, lose_after=BLOCK)).status_code == 400
        assert (await _upload(client, data)).status_code == 201
        await session_frames_sent(BUCKET)
        frames = [f for f in _frames(sockets[READER]) if "read_id" in f]
        assert len({frame["read_id"] for frame in frames}) == 1
        assert "discarded" not in {frame.get("outcome") for frame in frames}

    @pytest.mark.parametrize(
        "fields",
        [
            {"path": "../other"},
            {"cid": "bad"},
            {"offset": "4"},
            {"compressed": "true"},
            {"size": "1"},
        ],
    )
    async def test_only_a_plain_new_file_is_shared(self, client, sockets, fields):
        await _upload(client, b"a" * BLOCK, **fields)
        await session_frames_sent(BUCKET)
        assert not [f for f in _frames(sockets[READER]) if f.get("type") == "stream_open"]

    async def test_a_new_version_is_not_shared(self, client, root, sockets):
        (root / "clips").mkdir()
        (root / "clips/film.mkv").write_bytes(b"old")
        await _upload(client, b"a" * BLOCK)
        assert not [f for f in _frames(sockets[READER]) if f.get("type") == "stream_open"]


class TestResumedUploads:
    """What arrived before a lost connection is not sent again (ADR-0011)."""

    STATUS = f"{UPLOAD}/upload-status"
    DATA = b"a" * BLOCK + b"b" * BLOCK + b"tail"

    async def _offset(self, client, data: bytes = DATA) -> int:
        params = {
            "filename": "clips/film.mkv",
            "sha256sum": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }
        return (await client.get(self.STATUS, params=params)).json()["offset"]

    async def _continue(self, client, offset: int, *, lose_after: int | None = None, **fields):
        whole = {
            "size": str(len(self.DATA)),
            "sha256sum": hashlib.sha256(self.DATA).hexdigest(),
            "offset": str(offset),
        } | fields
        return await _upload(client, self.DATA[offset:], lose_after=lose_after, **whole)

    async def test_an_interrupted_upload_continues(self, client, root, sockets):
        assert (await _upload(client, self.DATA, lose_after=BLOCK)).status_code == 400
        assert not (root / "clips/film.mkv").exists()
        assert await self._offset(client) == BLOCK

        assert (await self._continue(client, BLOCK, lose_after=BLOCK)).status_code == 400
        assert await self._offset(client) == 2 * BLOCK

        response = await self._continue(client, 2 * BLOCK)
        assert response.status_code == 201, response.text
        assert (root / "clips/film.mkv").read_bytes() == self.DATA
        assert _files(root) == ["clips/film.mkv"]

    async def test_a_new_version_continues_too(self, client, root, sockets):
        (root / "clips").mkdir()
        (root / "clips/film.mkv").write_bytes(b"old")
        await _upload(client, self.DATA, lose_after=BLOCK)
        assert (root / "clips/film.mkv").read_bytes() == b"old"
        assert (await self._continue(client, BLOCK)).status_code == 201
        assert (root / "clips/film.mkv").read_bytes() == self.DATA

    async def test_the_early_readers_continue_too(self, client, root, sockets, monkeypatch):
        monkeypatch.setattr("hsync_common.stream_reads.UPLOAD_MIN_SIZE", BLOCK)
        await _upload(client, self.DATA, lose_after=BLOCK)
        assert (await self._continue(client, BLOCK)).status_code == 201
        await session_frames_sent(BUCKET)
        frames = [f for f in _frames(sockets[READER]) if "read_id" in f]
        assert len({frame["read_id"] for frame in frames}) == 1
        assert [f["available"] for f in frames if f["type"] == "stream_open"] == [0, BLOCK]
        manifest = await client.get(f"{READS}/{frames[0]['read_id']}/manifest")
        assert manifest.json()["blocks"] == [
            hashlib.sha256(part).hexdigest() for part in (b"a" * BLOCK, b"b" * BLOCK, b"tail")
        ]

    async def test_a_wrong_offset_keeps_what_arrived(self, client, root, sockets):
        await _upload(client, self.DATA, lose_after=BLOCK)
        response = await self._continue(client, 2 * BLOCK)
        assert response.status_code == 202 and response.json()["offset"] == BLOCK
        assert await self._offset(client) == BLOCK

    async def test_a_wrong_checksum_starts_over(self, client, root, sockets):
        await _upload(client, self.DATA, lose_after=BLOCK)
        assert (await self._continue(client, BLOCK, sha256sum="0" * 64)).status_code == 400
        assert _files(root) == []

    async def test_a_part_of_the_file_is_kept(self, client, root, sockets):
        size = {"size": str(len(self.DATA)), "sha256sum": hashlib.sha256(self.DATA).hexdigest()}
        response = await _upload(client, self.DATA[:BLOCK], **size)
        assert response.status_code == 202
        assert (await self._continue(client, BLOCK)).status_code == 201
        assert (root / "clips/film.mkv").read_bytes() == self.DATA

    async def test_a_rate_limited_upload_is_kept(self, client, root, sockets, monkeypatch):
        def refuse(*_args, **_kwargs):
            raise RateLimitExceeded(MagicMock(error_message="too many"))

        with monkeypatch.context() as patched:
            patched.setattr(limiter, "_check_request_limit", refuse)
            patched.setattr(limiter, "enabled", True)
            assert (await _upload(client, self.DATA)).status_code == 429
        # The last byte is left to send: a status probe discards a complete .hsync-part.
        assert await self._offset(client) == len(self.DATA) - 1
        assert (await self._continue(client, len(self.DATA) - 1)).status_code == 201
        assert (root / "clips/film.mkv").read_bytes() == self.DATA

    @pytest.mark.parametrize("fields", [{"cid": "bad"}, {"path": "../other"}])
    async def test_a_refused_sender_leaves_nothing(self, client, root, sockets, fields):
        await _upload(client, self.DATA, lose_after=BLOCK, **fields)
        assert _files(root) == []

    async def test_the_quota_covers_what_is_kept(self, client, root, sockets, monkeypatch):
        def refuse(*_args):
            raise StorageQuotaExceededError()

        monkeypatch.setattr("hsync_server.api.files.staged_upload.enforce_storage_quota", refuse)
        await _upload(client, self.DATA, lose_after=BLOCK)
        assert _files(root) == []

    async def test_a_sender_that_stalls_can_continue(self, client, test_app, root, sockets):
        app = MaxRequestSizeMiddleware(test_app, max_size=100 * BLOCK, stall_timeout_s=0.3)

        async def stall(sent: int) -> None:
            await asyncio.sleep(5 if sent == BLOCK else 0)

        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport, base_url="http://test", headers=client.headers
        ) as slow:
            assert (await _upload(slow, self.DATA, stall)).status_code == 408
        assert await self._offset(client) == BLOCK
        assert (await self._continue(client, BLOCK)).status_code == 201

    async def test_a_silent_connection_is_released_for_the_next_one(
        self, client, root, sockets, monkeypatch
    ):
        probed: list[int] = []

        async def probe(sent: int) -> None:
            if sent == BLOCK:
                probed.append(await self._offset(client))
                monkeypatch.setattr("hsync_server.api.files.staged_upload._STALLED_S", 0.0)
                probed.append(await self._offset(client))
                assert (await self._continue(client, BLOCK)).status_code == 201

        assert (await _upload(client, self.DATA, probe)).status_code >= 400
        # A connection that still receives is left alone.
        assert probed == [0, BLOCK]
        assert (root / "clips/film.mkv").read_bytes() == self.DATA
        assert _files(root) == ["clips/film.mkv"]

    async def test_a_refusal_keeps_the_earlier_attempt(self, client, root, sockets, monkeypatch):
        await _upload(client, self.DATA, lose_after=BLOCK)

        def refuse(*_args, **_kwargs):
            raise StorageQuotaExceededError()

        with monkeypatch.context() as patched:
            patched.setattr("hsync_server.api.files.upload.enforce_storage_quota", refuse)
            patched.setattr("hsync_server.api.files.staged_upload.enforce_storage_quota", refuse)
            assert (await self._continue(client, BLOCK)).status_code == 403
        assert await self._offset(client) == BLOCK
        assert (await self._continue(client, BLOCK)).status_code == 201

    async def test_an_admin_from_another_network_stores_nothing(
        self, client, root, sockets, monkeypatch
    ):
        monkeypatch.setattr(
            "hsync_server.api.files.staged_upload.admin_network_allowed", lambda _address: False
        )
        seen: list[list[Path]] = []

        async def look(_sent: int) -> None:
            seen.append(_staging(root))

        await _upload(client, self.DATA, look)
        assert seen and not any(seen)

    async def test_a_mounted_directory_receives_its_own_files(
        self, client, root, sockets, monkeypatch
    ):
        (root / "clips").mkdir()
        seen: list[bool] = []

        async def look(_sent: int) -> None:
            seen.append(any(is_stream_staging(p.name) for p in (root / "clips").iterdir()))

        monkeypatch.setattr(
            "hsync_server.api.files.staged_upload._device", lambda path: len(str(path))
        )
        assert (await _upload(client, self.DATA, look)).status_code == 201
        assert all(seen)
        assert _files(root) == ["clips/film.mkv"]


def _files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())

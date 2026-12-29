# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""What a request destroys or replaces stays recoverable, and only what it named goes.

Deletions (REST and event channel, files and trees) and replacements (uploads,
symlinks) preserve the content in the history store first (ADR-0057).
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from hsync_common.constants import PARTIAL_DOWNLOAD_SUFFIX
from hsync_common.path_validation import is_internal_name
from hsync_common.protocol.rest import REST_TOMBSTONES_SUFFIX
from hsync_common.transfer_paths import transfer_sidecar
from httpx import AsyncClient

from hsync_server import config, history, maintenance, storage_quota
from hsync_server.api.connection_manager import ConnectionManager
from hsync_server.api.events_handlers.handlers import handle_deleted_event, handle_symlink_event
from hsync_server.api.files import upload as upload_mod
from hsync_server.constants import HSYNCKEEP_FILENAME
from hsync_server.main import _LARGE_BODY_SUFFIXES
from hsync_server.versions import record_version

CID = "TestClientXY1k4567890"
BUCKET = "keep"


@pytest.fixture
def bucket_dir() -> Path:
    path = Path(config.get_buckets_path()) / BUCKET
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def sent(monkeypatch) -> AsyncMock:
    send = AsyncMock()
    monkeypatch.setattr(ConnectionManager, "send_message", send)
    return send


def _preserved() -> set[tuple[str, str]]:
    return {(item.entry["relpath"], item.entry["sha256"]) for item in history.entries(BUCKET)}


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _write(path: Path, payload: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _listed(relpath: str, payload: bytes, vclock: dict[str, int] | None = None) -> dict:
    version = None
    if vclock is not None:
        version = {"vclock": vclock, "version_id": "ab" * 16}
    return {"filepath": relpath, "sha256sum": _sha(payload), "version": version}


class TestEventDeletions:
    async def test_a_deleted_file_is_preserved(self, bucket_dir, sent):
        _write(bucket_dir / "a.txt", b"alpha")

        await handle_deleted_event(
            {"filepath": "a.txt", "sha256sum": _sha(b"alpha")}, str(bucket_dir), BUCKET, CID
        )

        assert not (bucket_dir / "a.txt").exists()
        assert _preserved() == {("a.txt", _sha(b"alpha"))}

    async def test_a_deleted_tree_is_preserved(self, bucket_dir, sent):
        _write(bucket_dir / "docs" / "sub" / "a.txt", b"alpha")
        _write(bucket_dir / "docs" / HSYNCKEEP_FILENAME, b"")

        event = await handle_deleted_event(
            {"path": "docs", "files": [_listed("docs/sub/a.txt", b"alpha")]},
            str(bucket_dir),
            BUCKET,
            CID,
        )

        assert event is not None
        assert not (bucket_dir / "docs").exists()
        assert _preserved() == {("docs/sub/a.txt", _sha(b"alpha"))}
        sent.assert_not_awaited()

    async def test_a_tree_delete_keeps_what_the_device_never_saw(self, bucket_dir, sent):
        docs = bucket_dir / "docs"
        _write(docs / "old.txt", b"old")
        _write(docs / "edited" / "b.txt", b"newer content")
        _write(docs / "new.txt", b"never seen")
        record_version(
            BUCKET,
            str(bucket_dir),
            str(docs / "edited" / "b.txt"),
            _sha(b"newer content"),
            vclock={"B" * 21: 2},
        )

        event = await handle_deleted_event(
            {
                "path": "docs",
                "files": [
                    _listed("docs/old.txt", b"old"),
                    _listed("docs/edited/b.txt", b"older content", {"B" * 21: 1}),
                ],
            },
            str(bucket_dir),
            BUCKET,
            CID,
        )

        assert not (docs / "old.txt").exists()
        assert (docs / "edited" / "b.txt").read_bytes() == b"newer content"
        assert (docs / "new.txt").read_bytes() == b"never seen"
        # The broadcast names only what is gone ...
        assert [entry["filepath"] for entry in event.to_dict()["src"]["files"]] == ["docs/old.txt"]
        # ... and what stayed is announced again, to the sender as well.
        announced = [call.args[0] for call in sent.await_args_list]
        assert {(item.name, item.to_dict()["src"]["filepath"]) for item in announced} == {
            ("added", "docs/edited/b.txt"),
            ("added", "docs/new.txt"),
        }
        assert all(item.cid != CID for item in announced)

    async def test_a_tree_delete_without_its_files_is_refused(self, bucket_dir, sent):
        _write(bucket_dir / "docs" / "a.txt", b"alpha")

        with pytest.raises(ValueError, match="files"):
            await handle_deleted_event({"path": "docs"}, str(bucket_dir), BUCKET, CID)

        assert (bucket_dir / "docs" / "a.txt").exists()


class TestSymlinkReplacement:
    async def test_the_event_preserves_the_replaced_file(self, bucket_dir):
        _write(bucket_dir / "t.txt", b"target")
        _write(bucket_dir / "l", b"alpha")

        await handle_symlink_event(
            {"type": "symlink", "filepath": "l", "target": "t.txt"}, str(bucket_dir), BUCKET, CID
        )

        assert os.readlink(bucket_dir / "l") == "t.txt"
        assert _preserved() == {("l", _sha(b"alpha"))}

    async def test_the_endpoint_preserves_the_replaced_file(self, client: AsyncClient, bucket_dir):
        _write(bucket_dir / "t.txt", b"target")
        _write(bucket_dir / "l", b"alpha")

        response = await client.post(
            f"/api/v1/buckets/{BUCKET}/symlinks",
            params={"cid": CID, "path": "l", "target": "t.txt"},
        )

        assert response.status_code in (200, 201), response.text
        assert _preserved() == {("l", _sha(b"alpha"))}


class TestUploadReplacement:
    async def test_a_version_written_while_receiving_is_preserved(
        self, client: AsyncClient, bucket_dir, monkeypatch
    ):
        target = _write(bucket_dir / "a.txt", b"first")
        publish = upload_mod.arbitrate_publish_upload

        async def publish_after_another_writer(**kwargs):
            other = _write(bucket_dir / "other.tmp", b"second")
            os.replace(other, target)
            return await publish(**kwargs)

        monkeypatch.setattr(upload_mod, "arbitrate_publish_upload", publish_after_another_writer)

        response = await client.post(
            f"/api/v1/buckets/{BUCKET}/files",
            files={"file": ("a.txt", io.BytesIO(b"third"), "text/plain")},
            data={"cid": CID, "path": "", "permissions": "644", "sha256sum": _sha(b"third")},
        )

        assert response.status_code == 201, response.text
        assert target.read_bytes() == b"third"
        assert ("a.txt", _sha(b"second")) in _preserved()
        # No overwrite snapshot is left behind.
        assert not [name for name in os.listdir(bucket_dir) if is_internal_name(name)]


class TestRestDirectoryDelete:
    @pytest.mark.parametrize("name", [".", "docs"])
    async def test_a_directory_is_not_a_file(self, client: AsyncClient, bucket_dir, name):
        _write(bucket_dir / "docs" / "a.txt", b"alpha")

        response = await client.request(
            "DELETE", f"/api/v1/buckets/{BUCKET}/files", data={"cid": CID, "filename": name}
        )

        assert response.status_code == 400, response.text
        assert (bucket_dir / "docs" / "a.txt").exists()


class TestResumablePartials:
    def test_a_partial_file_counts_against_the_quota(self, bucket_dir):
        _write(bucket_dir / "a.txt", b"12345")
        _write(Path(transfer_sidecar(bucket_dir / "b.bin", PARTIAL_DOWNLOAD_SUFFIX)), b"123")

        assert storage_quota._walk_size(bucket_dir) == 8

    def test_an_abandoned_partial_file_is_removed(self, bucket_dir):
        partial = _write(
            Path(transfer_sidecar(bucket_dir / "b.bin", PARTIAL_DOWNLOAD_SUFFIX)), b"1"
        )
        kept = _write(bucket_dir / "a.txt", b"alpha")
        later = time.time() + 3600

        removed = maintenance.prune_stale_partials(
            buckets_root=bucket_dir.parent, older_than_s=60, now=later
        )

        assert removed == [partial]
        assert kept.exists() and not partial.exists()


def test_the_tombstone_route_takes_a_large_body():
    assert REST_TOMBSTONES_SUFFIX in _LARGE_BODY_SUFFIXES


class TestMessageBudget:
    async def test_a_frame_over_budget_waits_for_it(self, monkeypatch):
        from hsync_server.api import events

        bucket = MagicMock()
        bucket.charge.side_effect = [0.5, None]
        slept: list[float] = []

        async def fake_sleep(delay: float) -> None:
            slept.append(delay)

        monkeypatch.setattr(asyncio, "sleep", fake_sleep)
        parsed = MagicMock(return_value={})
        monkeypatch.setattr(events, "loads", parsed)

        await events._process_one_message("{}", bucket, CID, BUCKET, MagicMock(), MagicMock())

        assert slept == [0.5]
        parsed.assert_called_once()

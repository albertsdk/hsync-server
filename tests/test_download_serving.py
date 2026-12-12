# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""The download endpoint describes and serves one version from one descriptor.

The checksum header and the bytes in the body must belong to the same content
version even while the bucket is being written: the endpoint `fstat`s the
descriptor it serves, hashes exactly that length, and streams the same range, so
a concurrent replace or append cannot make the two disagree (ADR-0063).
"""

import asyncio
import hashlib
import os
import shutil

import pytest
from hsync_common.hashing import digest_of_descriptor

from hsync_server.api.files.download import (
    _iter_descriptor,
    _open_serving_file,
)


@pytest.fixture
def bucket(tmp_path, monkeypatch):
    """A bucket root the served files live in (the open is bucket-relative)."""
    monkeypatch.setattr("hsync_server.api.files.download.get_buckets_path", lambda: str(tmp_path))
    root = tmp_path / "b"
    root.mkdir()
    return root


def _collect(chunks) -> bytes:
    """Drain an async byte iterator (the response body) into one buffer."""

    async def _run() -> bytes:
        return b"".join([chunk async for chunk in chunks])

    return asyncio.run(_run())


class TestServeAndDescribe:
    def test_the_advertised_digest_matches_the_served_bytes(self, bucket):
        target = bucket / "f.bin"
        content = b"payload" * 100
        target.write_bytes(content)

        stream, st = _open_serving_file("b", "f.bin")
        digest = digest_of_descriptor(stream, length=st.st_size)
        body = _collect(_iter_descriptor(stream, 0, st.st_size))

        assert body == content
        assert digest == hashlib.sha256(body).hexdigest()

    def test_a_replace_after_the_open_serves_the_version_it_described(self, bucket):
        target = bucket / "f.bin"
        replaced = b"the version that will be replaced"
        target.write_bytes(replaced)
        stream, st = _open_serving_file("b", "f.bin")
        digest = digest_of_descriptor(stream, length=st.st_size)

        replacement = bucket / "replacement.bin"
        replacement.write_bytes(b"a completely different version of the file")
        os.replace(replacement, target)

        body = _collect(_iter_descriptor(stream, 0, st.st_size))

        assert body == replaced
        assert digest == hashlib.sha256(body).hexdigest()

    def test_a_parent_swapped_for_a_symlink_is_refused(self, bucket, tmp_path):
        """A directory replaced by an escaping link after validation cannot redirect the read."""
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.bin").write_bytes(b"cross-bucket")
        sub = bucket / "sub"
        sub.mkdir()
        (sub / "f.bin").write_bytes(b"legitimate")

        # The attacker swaps the resolved parent for a link to the other tree.
        shutil.rmtree(sub)
        sub.symlink_to(outside)

        with pytest.raises(PermissionError):
            _open_serving_file("b", "sub/f.bin")

    def test_an_in_bucket_symlink_endpoint_is_served(self, bucket):
        """Static-server semantics: a link whose target stays in the bucket is served."""
        (bucket / "real.bin").write_bytes(b"target-bytes")
        (bucket / "link.bin").symlink_to("real.bin")

        stream, st = _open_serving_file("b", "link.bin")
        body = _collect(_iter_descriptor(stream, 0, st.st_size))

        assert body == b"target-bytes"

    def test_an_append_after_the_open_never_changes_the_described_bytes(self, bucket):
        target = bucket / "growing.bin"
        target.write_bytes(b"prefix")
        stream, st = _open_serving_file("b", "growing.bin")
        digest = digest_of_descriptor(stream, length=st.st_size)

        with target.open("ab") as handle:
            handle.write(b"-appended-after-the-hash")

        body = _collect(_iter_descriptor(stream, 0, st.st_size))

        assert body == b"prefix"
        assert digest == hashlib.sha256(body).hexdigest()

    def test_a_range_streams_exactly_the_requested_slice(self, bucket):
        target = bucket / "f.bin"
        content = bytes(range(256)) * 8
        target.write_bytes(content)
        stream, st = _open_serving_file("b", "f.bin")

        body = _collect(_iter_descriptor(stream, 40, 100))

        assert st.st_size == len(content)
        assert body == content[40:100]


class TestDownloadBudget:
    """Concurrent streams are capped: an exhausted budget answers 503, not a stream."""

    def test_an_exhausted_budget_refuses_the_slot(self, monkeypatch):
        from hsync_server.api.files import download

        monkeypatch.setattr(download, "get_max_concurrent_downloads", lambda: 1)
        monkeypatch.setattr(download, "_ACTIVE_DOWNLOADS", 1)

        assert download._acquire_download_slot() is False

    def test_the_slot_is_returned_after_release(self, monkeypatch):
        from hsync_server.api.files import download

        monkeypatch.setattr(download, "get_max_concurrent_downloads", lambda: 1)
        monkeypatch.setattr(download, "_ACTIVE_DOWNLOADS", 0)

        assert download._acquire_download_slot() is True
        assert download._acquire_download_slot() is False
        download._release_download_slot()
        assert download._acquire_download_slot() is True
        download._release_download_slot()

    def test_zero_disables_the_budget(self, monkeypatch):
        from hsync_server.api.files import download

        monkeypatch.setattr(download, "get_max_concurrent_downloads", lambda: 0)
        monkeypatch.setattr(download, "_ACTIVE_DOWNLOADS", 1000)

        assert download._acquire_download_slot() is True
        download._release_download_slot()

    def test_the_refusal_is_a_503(self):
        from hsync_server.api.files.download import _too_many_downloads

        response = _too_many_downloads()

        assert response.status_code == 503
        assert response.headers["Retry-After"] == "1"

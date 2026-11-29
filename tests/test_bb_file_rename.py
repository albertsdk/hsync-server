# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Black-box tests for the move/rename endpoint (`PATCH …/files`).

A peer that renamed a file while offline asks the server to move its copy
instead of re-uploading it. The suite drives the real server over HTTP and
asserts the documented move semantics: the destination entry appears without a
payload, the vacated path keeps a deletion marker, and the guards (missing
source, occupied destination, checksum, unsafe path) answer as specified.
"""

import hashlib
import os

import httpx
import pytest

_BB_SERVER_ENABLED = os.environ.get("HSYNC_BB_SERVER") == "1"
_BB_SERVER_REASON = "Black-box server-mode tests require HSYNC_BB_SERVER=1"

pytestmark = [
    pytest.mark.skipif(not _BB_SERVER_ENABLED, reason=_BB_SERVER_REASON),
    pytest.mark.usefixtures("bb_http"),
]

_CID = "bbclient0001bbcltBB10"


def _move(client: httpx.Client, bucket: str, src: str, dst: str, **extra: str) -> httpx.Response:
    return client.patch(
        f"/api/v1/buckets/{bucket}/files",
        params={"src": src, "dst": dst, "cid": _CID, **extra},
    )


def _listing(client: httpx.Client, bucket: str) -> list[dict]:
    r = client.get(f"/api/v1/buckets/{bucket}/files")
    assert r.status_code == 200, r.text
    return r.json()


def _paths(client: httpx.Client, bucket: str) -> set[str]:
    return {e["filepath"] for e in _listing(client, bucket)}


class TestMoveHappyPath:
    def test_move_renames_without_sending_content(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a stored file and a peer that renamed it locally
        sample = bb_sample(prefix="mv", size=64)
        bb_upload(bb_http, bb_bucket, sample.name, sample.payload)
        dst = "renamed-" + sample.name

        # When the move is requested (no payload, only the two paths)
        r = _move(bb_http, bb_bucket, sample.name, dst)

        # Then the server answers with the destination entry and its new base
        assert r.status_code == 200
        body = r.json()
        assert set(body) >= {"info", "file", "version"}
        assert body["file"]["filepath"] == dst
        # And the listing holds the destination only
        assert _paths(bb_http, bb_bucket) == {dst}

    def test_moved_file_keeps_its_bytes_and_tombstones_the_source(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a stored file being moved
        sample = bb_sample(prefix="mv", size=128)
        bb_upload(bb_http, bb_bucket, sample.name, sample.payload)
        dst = "moved-" + sample.name
        assert _move(bb_http, bb_bucket, sample.name, dst).status_code == 200

        # When downloading the destination and listing the deletion markers
        dl = bb_http.get(f"/api/v1/buckets/{bb_bucket}/files/download", params={"filename": dst})
        markers = bb_http.get(f"/api/v1/buckets/{bb_bucket}/tombstones").json()

        # Then the content is unchanged and the vacated path carries a marker,
        # so a peer that was offline does not resurrect it
        assert dl.status_code == 200
        assert dl.content == sample.payload
        assert len(markers) == 1
        assert next(iter(markers.values()))["sha256"] == hashlib.sha256(sample.payload).hexdigest()

    def test_move_honours_an_optional_permissions_update(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a stored file with default permissions
        sample = bb_sample(prefix="mv", size=8)
        bb_upload(bb_http, bb_bucket, sample.name, sample.payload, permissions="644")
        dst = "perm-" + sample.name

        # When the move carries the local mode of the renamed copy
        r = _move(bb_http, bb_bucket, sample.name, dst, permissions="600")

        # Then the destination reflects the mode the upload would have carried
        assert r.status_code == 200
        entry = next(e for e in _listing(bb_http, bb_bucket) if e["filepath"] == dst)
        assert entry["permissions"] == "600"


class TestMoveRejections:
    def test_missing_source_returns_404(self, bb_http: httpx.Client, bb_bucket: str):
        # Given a bucket with no such entry
        # When a move references it
        r = _move(bb_http, bb_bucket, "ghost.bin", "target.bin")

        # Then the server reports the source as not found
        assert r.status_code == 404

    def test_occupied_destination_returns_409(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given two distinct files in the same bucket
        src = bb_sample(prefix="src", size=8)
        dst = bb_sample(prefix="dst", size=8)
        bb_upload(bb_http, bb_bucket, src.name, src.payload)
        bb_upload(bb_http, bb_bucket, dst.name, dst.payload)

        # When a move targets the occupied path
        r = _move(bb_http, bb_bucket, src.name, dst.name)

        # Then it is refused as a conflict and both files stay where they are
        assert r.status_code == 409
        assert _paths(bb_http, bb_bucket) == {src.name, dst.name}

    def test_checksum_guard_mismatch_returns_409(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a stored file whose guarded checksum no longer matches
        sample = bb_sample(prefix="mv", size=8)
        bb_upload(bb_http, bb_bucket, sample.name, sample.payload)

        # When the caller guards the move with a wrong SHA-256
        r = _move(bb_http, bb_bucket, sample.name, "guarded.bin", expected_sha256="0" * 64)

        # Then the move is refused instead of moving stale content
        assert r.status_code == 409
        assert _paths(bb_http, bb_bucket) == {sample.name}

    def test_checksum_guard_match_allows_the_move(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a stored file and its real checksum
        sample = bb_sample(prefix="mv", size=8)
        bb_upload(bb_http, bb_bucket, sample.name, sample.payload)
        sha = hashlib.sha256(sample.payload).hexdigest()

        # When the move is guarded with that checksum
        r = _move(bb_http, bb_bucket, sample.name, "guarded.bin", expected_sha256=sha)

        # Then the move proceeds
        assert r.status_code == 200
        assert _paths(bb_http, bb_bucket) == {"guarded.bin"}

    def test_escaping_source_path_returns_400(self, bb_http: httpx.Client, bb_bucket: str):
        # Given a bucket
        # When the source path leaves it
        r = _move(bb_http, bb_bucket, "../outside.bin", "inside.bin")

        # Then the request is rejected as an unsafe path
        assert r.status_code == 400

    def test_escaping_destination_path_returns_400(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a stored file
        sample = bb_sample(prefix="mv", size=8)
        bb_upload(bb_http, bb_bucket, sample.name, sample.payload)

        # When the destination leaves the bucket
        r = _move(bb_http, bb_bucket, sample.name, "../outside.bin")

        # Then the request is rejected and the file is untouched
        assert r.status_code == 400
        assert _paths(bb_http, bb_bucket) == {sample.name}

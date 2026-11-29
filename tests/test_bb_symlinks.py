# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Black-box tests for structural symlink replication.

Drives the real server over HTTP only: ``POST /symlinks`` creates the link from
the (path, target) pair, and every documented per-operation semantic is observed
through the public surface (listing, download, delete, move) instead of the
filesystem or any internal helper.
"""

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


def _create_link(
    client: httpx.Client, bucket: str, path: str, target: str, cid: str = _CID
) -> httpx.Response:
    return client.post(
        f"/api/v1/buckets/{bucket}/symlinks",
        params={"path": path, "target": target, "cid": cid},
    )


def _entries_at(client: httpx.Client, bucket: str, filepath: str) -> list[dict]:
    """Listing entries whose bucket-relative path is *filepath* (empty when absent)."""
    r = client.get(f"/api/v1/buckets/{bucket}/files")
    assert r.status_code == 200, r.text
    return [e for e in r.json() if e.get("filepath") == filepath]


class TestSymlinkCreate:
    def test_created_link_is_listed_with_its_target(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a bucket holding a regular file
        target = bb_sample(prefix="tgt", size=16)
        assert bb_upload(bb_http, bb_bucket, target.name, target.payload).status_code == 201

        # When the peer replicates a symlink pointing at it
        r = _create_link(bb_http, bb_bucket, "link.bin", target.name)

        # Then the link exists as a structural entry carrying its target
        assert r.status_code == 201
        assert r.json() == {"status": "created"}
        entries = _entries_at(bb_http, bb_bucket, "link.bin")
        assert len(entries) == 1
        assert entries[0]["type"] == "symlink"
        assert entries[0]["target"] == target.name
        # And the target is still an ordinary file entry (no structural type)
        target_entries = _entries_at(bb_http, bb_bucket, target.name)
        assert len(target_entries) == 1
        assert "type" not in target_entries[0]

    def test_link_replaces_the_regular_file_at_the_same_path(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a regular file that occupies the link's future path
        target = bb_sample(prefix="tgt", size=16)
        bb_upload(bb_http, bb_bucket, target.name, target.payload)
        bb_upload(bb_http, bb_bucket, "same.bin", b"stale content")

        # When a link is created on that path
        r = _create_link(bb_http, bb_bucket, "same.bin", target.name)

        # Then the entry becomes the link, and downloading it serves the target
        assert r.status_code == 201
        entry = _entries_at(bb_http, bb_bucket, "same.bin")[0]
        assert entry["type"] == "symlink"
        dl = bb_http.get(
            f"/api/v1/buckets/{bb_bucket}/files/download", params={"filename": "same.bin"}
        )
        assert dl.status_code == 200
        assert dl.content == target.payload

    def test_nested_link_is_created_with_its_parents(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a target inside a subdirectory
        target = bb_sample(prefix="tgt", size=8)
        bb_upload(bb_http, bb_bucket, target.name, target.payload, path="docs")

        # When a link is replicated into a directory that does not exist yet
        r = _create_link(bb_http, bb_bucket, "deep/nested/link.bin", "docs/" + target.name)

        # Then the link is created at its bucket-relative path, pointing at the target
        assert r.status_code == 201
        entries = _entries_at(bb_http, bb_bucket, "deep/nested/link.bin")
        assert len(entries) == 1
        assert entries[0]["type"] == "symlink"
        assert entries[0]["target"] == "docs/" + target.name


class TestSymlinkRejections:
    def test_target_escaping_the_bucket_is_rejected(self, bb_http: httpx.Client, bb_bucket: str):
        # Given a bucket with no entry pointing outside it
        # When a peer tries to plant a link whose target leaves the bucket
        r = _create_link(bb_http, bb_bucket, "escape.bin", "../outside.txt")

        # Then the request is refused and nothing is created
        assert r.status_code == 400
        assert _entries_at(bb_http, bb_bucket, "escape.bin") == []

    def test_path_escaping_the_bucket_is_rejected(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given an existing in-bucket target
        target = bb_sample(prefix="tgt", size=4)
        bb_upload(bb_http, bb_bucket, target.name, target.payload)

        # When the link path itself escapes the bucket
        r = _create_link(bb_http, bb_bucket, "../escape.bin", target.name)

        # Then it is refused
        assert r.status_code == 400

    def test_empty_target_is_rejected(self, bb_http: httpx.Client, bb_bucket: str):
        # Given a link path inside the bucket
        # When the target is empty (a peer sending a broken structural pair)
        r = _create_link(bb_http, bb_bucket, "empty.bin", "")

        # Then the request is refused
        assert r.status_code == 400

    def test_non_empty_directory_at_the_path_is_refused(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a non-empty directory
        inner = bb_sample(prefix="inner", size=8)
        bb_upload(bb_http, bb_bucket, inner.name, inner.payload, path="occupied")

        # When a link tries to take the directory's path
        r = _create_link(bb_http, bb_bucket, "occupied", inner.name)

        # Then the replacement is refused and the directory keeps its content
        assert r.status_code == 400
        assert len(_entries_at(bb_http, bb_bucket, "occupied/" + inner.name)) == 1


class TestSymlinkDownloadAndDelete:
    def test_download_of_a_link_serves_the_target_content(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a link pointing at an in-bucket file
        target = bb_sample(prefix="tgt", size=32)
        bb_upload(bb_http, bb_bucket, target.name, target.payload)
        assert _create_link(bb_http, bb_bucket, "dl-link.bin", target.name).status_code == 201

        # When the link path is downloaded
        r = bb_http.get(
            f"/api/v1/buckets/{bb_bucket}/files/download", params={"filename": "dl-link.bin"}
        )

        # Then the target's bytes come back (static-server semantics)
        assert r.status_code == 200
        assert r.content == target.payload

    def test_delete_removes_the_link_and_keeps_the_target(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a link and the file it points at
        target = bb_sample(prefix="tgt", size=16)
        bb_upload(bb_http, bb_bucket, target.name, target.payload)
        assert _create_link(bb_http, bb_bucket, "rm-link.bin", target.name).status_code == 201

        # When the link is deleted
        r = bb_http.request(
            "DELETE",
            f"/api/v1/buckets/{bb_bucket}/files",
            data={"cid": _CID, "filename": "rm-link.bin"},
        )

        # Then the link is gone while the target is untouched
        assert r.status_code == 200
        assert _entries_at(bb_http, bb_bucket, "rm-link.bin") == []
        dl = bb_http.get(
            f"/api/v1/buckets/{bb_bucket}/files/download", params={"filename": target.name}
        )
        assert dl.status_code == 200
        assert dl.content == target.payload


class TestSymlinkIsNotMoved:
    def test_move_endpoint_refuses_a_symlink_source(
        self, bb_upload, bb_http: httpx.Client, bb_bucket: str, bb_sample
    ):
        # Given a valid link
        target = bb_sample(prefix="tgt", size=8)
        bb_upload(bb_http, bb_bucket, target.name, target.payload)
        assert _create_link(bb_http, bb_bucket, "mv-link.bin", target.name).status_code == 201

        # When a peer asks the move endpoint to rename it
        r = bb_http.patch(
            f"/api/v1/buckets/{bb_bucket}/files",
            params={"src": "mv-link.bin", "dst": "mv-link-moved.bin"},
        )

        # Then the move is refused: links replicate as links, never by move
        assert r.status_code == 400
        assert len(_entries_at(bb_http, bb_bucket, "mv-link.bin")) == 1
        assert _entries_at(bb_http, bb_bucket, "mv-link-moved.bin") == []

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Integration tests for the metadata-only permission endpoints.

Covers the dedicated ``PATCH …/files/permissions`` endpoint (chmod without
any file payload) and the ``GET …/dirs`` directory-metadata listing used by
the download-only directory-permission converge.
"""

import hashlib
import io
import os
from pathlib import Path

import pytest
from httpx import AsyncClient


async def _upload(client: AsyncClient, bucket: str, name: str, content: bytes) -> None:
    """Upload one file through the public endpoint."""
    response = await client.post(
        f"/api/v1/buckets/{bucket}/files",
        files={"file": (name, io.BytesIO(content), "text/plain")},
        data={
            "cid": "TestClientX1234567890",
            "permissions": "644",
            "sha256sum": hashlib.sha256(content).hexdigest(),
        },
    )
    assert response.status_code == 201, response.text


class TestPatchFilePermissions:
    """PATCH /api/v1/buckets/{bucket}/files/permissions behaviour."""

    @pytest.mark.asyncio
    async def test_patch_updates_permissions_without_payload(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        # Given an uploaded file
        bucket_path = os.path.join(temp_buckets_dir, "permbucket")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket", "perm.bin", b"same bytes")

        # When the permissions are patched through the metadata-only endpoint
        response = await client.patch(
            "/api/v1/buckets/permbucket/files/permissions",
            params={
                "filename": "perm.bin",
                "permissions": "600",
                "cid": "TestClientX1234567890",
            },
        )

        # Then the endpoint reports success and applies the mode on disk
        assert response.status_code == 200, response.text
        assert response.json()["info"] == "Metadata updated"
        mode = oct(Path(bucket_path, "perm.bin").stat().st_mode & 0o777)
        assert mode == "0o600"

    @pytest.mark.asyncio
    async def test_patch_same_permissions_is_idempotent(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        bucket_path = os.path.join(temp_buckets_dir, "permbucket2")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket2", "idem.bin", b"idem")

        response = await client.patch(
            "/api/v1/buckets/permbucket2/files/permissions",
            params={"filename": "idem.bin", "permissions": "644"},
        )

        assert response.status_code == 200
        assert response.json()["info"] == "Metadata already current"

    @pytest.mark.asyncio
    async def test_patch_updates_mtime_without_payload(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        # Content-identical metadata propagation: a plain touch must converge.
        bucket_path = os.path.join(temp_buckets_dir, "permbucket_mtime")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket_mtime", "touched.bin", b"same bytes")
        target = Path(bucket_path, "touched.bin")
        new_mtime = 1_700_000_000
        assert int(target.stat().st_mtime) != new_mtime

        response = await client.patch(
            "/api/v1/buckets/permbucket_mtime/files/permissions",
            params={
                "filename": "touched.bin",
                "permissions": "644",  # unchanged: only the mtime diverges
                "mtime": str(new_mtime),
            },
        )

        assert response.status_code == 200, response.text
        assert response.json()["info"] == "Metadata updated"
        assert int(target.stat().st_mtime) == new_mtime
        # Content (and therefore the dedup hash) must be untouched.
        assert target.read_bytes() == b"same bytes"

    @pytest.mark.asyncio
    async def test_patch_same_mtime_is_idempotent(self, client: AsyncClient, temp_buckets_dir: str):
        bucket_path = os.path.join(temp_buckets_dir, "permbucket_mtime2")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket_mtime2", "steady.bin", b"steady")
        target = Path(bucket_path, "steady.bin")
        current = int(target.stat().st_mtime)

        response = await client.patch(
            "/api/v1/buckets/permbucket_mtime2/files/permissions",
            params={"filename": "steady.bin", "permissions": "644", "mtime": str(current)},
        )

        assert response.status_code == 200
        assert response.json()["info"] == "Metadata already current"
        assert int(target.stat().st_mtime) == current

    @pytest.mark.asyncio
    async def test_patch_records_causal_version(self, client: AsyncClient, temp_buckets_dir: str):
        # A metadata-only change must be recorded as a real causal version, or
        # listings keep advertising the old mtime and every sync re-sends it.
        bucket_path = os.path.join(temp_buckets_dir, "permbucket_ver")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket_ver", "v.bin", b"bytes")
        new_mtime = 1_700_000_000

        response = await client.patch(
            "/api/v1/buckets/permbucket_ver/files/permissions",
            params={
                "filename": "v.bin",
                "permissions": "644",
                "mtime": str(new_mtime),
                "vclock": '{"ClientX1234567890": 2}',
                "version_id": "ver-1",
                "cid": "TestClientX1234567890",
            },
        )
        assert response.status_code == 200, response.text

        listing = await client.get("/api/v1/buckets/permbucket_ver/files")
        assert listing.status_code == 200, listing.text
        entry = next(f for f in listing.json() if f["filepath"] == "v.bin")
        assert entry["version"]["corrected_mtime"] == new_mtime
        assert entry["version"]["vclock"] == {"ClientX1234567890": 2}
        assert entry["version"]["version_id"] == "ver-1"

    @pytest.mark.asyncio
    async def test_patch_applies_raw_mtime_without_corrected(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        # A clock-free peer cannot express a corrected time; it sends the raw
        # on-disk value, which must still converge.
        bucket_path = os.path.join(temp_buckets_dir, "permbucket_raw")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket_raw", "raw.bin", b"same bytes")
        target = Path(bucket_path, "raw.bin")
        raw = 1_700_000_000
        assert int(target.stat().st_mtime) != raw

        response = await client.patch(
            "/api/v1/buckets/permbucket_raw/files/permissions",
            params={"filename": "raw.bin", "permissions": "644", "raw_mtime": str(raw)},
        )

        assert response.status_code == 200, response.text
        assert response.json()["info"] == "Metadata updated"
        assert int(target.stat().st_mtime) == raw
        assert target.read_bytes() == b"same bytes"

    @pytest.mark.asyncio
    async def test_patch_clamps_far_future_raw_mtime(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        bucket_path = os.path.join(temp_buckets_dir, "permbucket_rawclamp")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket_rawclamp", "raw2.bin", b"same bytes")
        target = Path(bucket_path, "raw2.bin")

        response = await client.patch(
            "/api/v1/buckets/permbucket_rawclamp/files/permissions",
            params={"filename": "raw2.bin", "permissions": "644", "raw_mtime": str(10**12)},
        )

        assert response.status_code == 200, response.text
        assert int(target.stat().st_mtime) < 10**12

    @pytest.mark.asyncio
    async def test_patch_records_a_version_for_raw_mtime(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        bucket_path = os.path.join(temp_buckets_dir, "permbucket_rawver")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket_rawver", "rv.bin", b"bytes")
        raw = 1_700_000_000

        response = await client.patch(
            "/api/v1/buckets/permbucket_rawver/files/permissions",
            params={"filename": "rv.bin", "permissions": "644", "raw_mtime": str(raw)},
        )
        assert response.status_code == 200, response.text

        listing = await client.get("/api/v1/buckets/permbucket_rawver/files")
        assert listing.status_code == 200, listing.text
        entry = next(f for f in listing.json() if f["filepath"] == "rv.bin")
        # No offset measured in tests, so the corrected equivalent is identity.
        assert entry["version"]["corrected_mtime"] == raw

    @pytest.mark.asyncio
    async def test_patch_rejects_invalid_vclock(self, client: AsyncClient, temp_buckets_dir: str):
        bucket_path = os.path.join(temp_buckets_dir, "permbucket_badvc")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket_badvc", "bad.bin", b"x")

        response = await client.patch(
            "/api/v1/buckets/permbucket_badvc/files/permissions",
            params={"filename": "bad.bin", "permissions": "644", "vclock": "not-json"},
        )

        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_patch_strips_special_bits(self, client: AsyncClient, temp_buckets_dir: str):
        bucket_path = os.path.join(temp_buckets_dir, "permbucket3")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket3", "setuid.bin", b"x")

        response = await client.patch(
            "/api/v1/buckets/permbucket3/files/permissions",
            params={"filename": "setuid.bin", "permissions": "4755"},
        )

        assert response.status_code == 200
        # setuid must never be applied on behalf of a remote peer
        mode = Path(bucket_path, "setuid.bin").stat().st_mode & 0o7777
        assert mode == 0o755

    @pytest.mark.asyncio
    async def test_patch_works_on_a_write_only_file(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        """A ``0200`` file cannot be opened for reading: the metadata path must still work."""
        bucket_path = os.path.join(temp_buckets_dir, "permbucket-wo")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket-wo", "secret.bin", b"x")
        target = Path(bucket_path, "secret.bin")
        os.chmod(target, 0o200)

        response = await client.patch(
            "/api/v1/buckets/permbucket-wo/files/permissions",
            params={"filename": "secret.bin", "permissions": "600"},
        )

        assert response.status_code == 200
        assert target.stat().st_mode & 0o777 == 0o600

    @pytest.mark.asyncio
    async def test_patch_missing_file_returns_404(self, client: AsyncClient, temp_buckets_dir: str):
        os.makedirs(os.path.join(temp_buckets_dir, "permbucket4"))

        response = await client.patch(
            "/api/v1/buckets/permbucket4/files/permissions",
            params={"filename": "ghost.bin", "permissions": "600"},
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_patch_invalid_permission_format_returns_400(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        os.makedirs(os.path.join(temp_buckets_dir, "permbucket5"))

        response = await client.patch(
            "/api/v1/buckets/permbucket5/files/permissions",
            params={"filename": "x.bin", "permissions": "888"},
        )

        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_patch_traversal_path_is_rejected(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        os.makedirs(os.path.join(temp_buckets_dir, "permbucket6"))

        response = await client.patch(
            "/api/v1/buckets/permbucket6/files/permissions",
            params={"filename": "../escape.bin", "permissions": "600"},
        )

        assert response.status_code in (400, 422)

    @pytest.mark.asyncio
    async def test_patch_nested_path(self, client: AsyncClient, temp_buckets_dir: str):
        bucket_path = os.path.join(temp_buckets_dir, "permbucket7")
        os.makedirs(bucket_path)
        await _upload(client, "permbucket7", "nested.bin", b"nested")
        os.makedirs(os.path.join(bucket_path, "a", "b"), exist_ok=True)
        nested = os.path.join(bucket_path, "a", "b", "nested.bin")
        os.replace(os.path.join(bucket_path, "nested.bin"), nested)

        response = await client.patch(
            "/api/v1/buckets/permbucket7/files/permissions",
            params={"filename": "a/b/nested.bin", "permissions": "640"},
        )

        assert response.status_code == 200
        assert oct(Path(nested).stat().st_mode & 0o777) == "0o640"

    @pytest.mark.asyncio
    async def test_patch_applies_when_the_content_guard_matches(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        """The metadata fast path is safe only while the content is unchanged."""
        bucket_path = os.path.join(temp_buckets_dir, "permguard1")
        os.makedirs(bucket_path)
        content = b"guarded"
        await _upload(client, "permguard1", "guarded.bin", content)

        response = await client.patch(
            "/api/v1/buckets/permguard1/files/permissions",
            params={
                "filename": "guarded.bin",
                "permissions": "640",
                "expected_sha256": hashlib.sha256(content).hexdigest(),
            },
        )

        assert response.status_code == 200, response.text
        assert oct(Path(bucket_path, "guarded.bin").stat().st_mode & 0o777) == "0o640"

    @pytest.mark.asyncio
    async def test_patch_refuses_a_stale_content_guard(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        """A concurrent write wins: the caller must re-upload instead."""
        bucket_path = os.path.join(temp_buckets_dir, "permguard2")
        os.makedirs(bucket_path)
        await _upload(client, "permguard2", "changed.bin", b"new content")

        response = await client.patch(
            "/api/v1/buckets/permguard2/files/permissions",
            params={
                "filename": "changed.bin",
                "permissions": "640",
                "expected_sha256": hashlib.sha256(b"what the peer saw").hexdigest(),
            },
        )

        assert response.status_code == 409
        assert oct(Path(bucket_path, "changed.bin").stat().st_mode & 0o777) != "0o640"

    @pytest.mark.asyncio
    async def test_patch_rejects_a_malformed_content_guard(
        self, client: AsyncClient, temp_buckets_dir: str
    ):
        bucket_path = os.path.join(temp_buckets_dir, "permguard3")
        os.makedirs(bucket_path)
        await _upload(client, "permguard3", "bad.bin", b"bytes")

        response = await client.patch(
            "/api/v1/buckets/permguard3/files/permissions",
            params={
                "filename": "bad.bin",
                "permissions": "640",
                "expected_sha256": "not-a-digest",
            },
        )

        assert response.status_code == 400


class TestListDirs:
    """GET /api/v1/buckets/{bucket}/dirs behaviour."""

    @pytest.mark.asyncio
    async def test_lists_directory_permissions(self, client: AsyncClient, temp_buckets_dir: str):
        bucket_path = os.path.join(temp_buckets_dir, "dirbucket")
        sub = os.path.join(bucket_path, "sub", "deep")
        os.makedirs(sub)
        os.chmod(sub, 0o700)

        response = await client.get("/api/v1/buckets/dirbucket/dirs")

        assert response.status_code == 200
        entries = {e["path"]: e["permissions"] for e in response.json()}
        assert "sub/deep" in entries
        assert entries["sub/deep"] == "700"

    @pytest.mark.asyncio
    async def test_missing_bucket_returns_404(self, client: AsyncClient):
        response = await client.get("/api/v1/buckets/ghostbucket/dirs")
        assert response.status_code == 404

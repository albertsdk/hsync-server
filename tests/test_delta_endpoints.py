# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Integration tests for the delta transfer REST endpoints."""

from __future__ import annotations

import json
import random
from hashlib import sha256
from pathlib import Path

import pytest
from hsync_common.delta import (
    apply_delta,
    compute_signatures,
    find_matches,
    optimal_block_size,
)
from hsync_common.models.delta import BlockSignature, DeltaOp
from httpx import ASGITransport, AsyncClient

from hsync_server.api.files.delta.tokens import delta_token_store

pytestmark = pytest.mark.anyio

BLOCK = 4096  # DELTA_BLOCK_SIZE_SMALL: files < 1 MB


@pytest.fixture(autouse=True)
def _reset_delta_state():
    """Isolate the global token store and signature cache between tests."""
    from hsync_server.api.files.delta import signatures as sig_module

    delta_token_store._tokens.clear()
    sig_module._signature_cache.clear()
    yield
    for entry in list(delta_token_store._tokens.values()):
        delta_token_store._delete_payload(entry)
    delta_token_store._tokens.clear()
    sig_module._signature_cache.clear()


@pytest.fixture
def bucket_dir(temp_buckets_dir: str) -> Path:
    """A bucket with one sizeable file, ready for delta operations."""
    d = Path(temp_buckets_dir) / "bucket1"
    d.mkdir(parents=True)
    return d


def _base_bytes(seed: int = 7, size: int = BLOCK * 12) -> bytes:
    rng = random.Random(seed)
    return bytes(rng.randrange(256) for _ in range(size))


def _write_base(bucket_dir: Path, data: bytes, rel: str = "docs/big.bin") -> str:
    target = bucket_dir / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return rel


# ---------------------------------------------------------------------------
# GET /delta/signatures (upload delta)
# ---------------------------------------------------------------------------


class TestGetSignatures:
    async def test_returns_signatures(self, client, bucket_dir):
        base = _base_bytes()
        rel = _write_base(bucket_dir, base)
        resp = await client.get(
            "/api/v1/buckets/bucket1/files/delta/signatures", params={"path": rel}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["block_size"] == optimal_block_size(len(base))
        assert body["file_size"] == len(base)
        assert body["sha256"] == sha256(base).hexdigest()
        assert len(body["signatures"]) == 12
        first = body["signatures"][0]
        assert first["index"] == 0 and first["offset"] == 0 and first["length"] == BLOCK
        assert first["strong"] == sha256(base[:BLOCK]).hexdigest()

    async def test_missing_file_is_404(self, client, bucket_dir):
        resp = await client.get(
            "/api/v1/buckets/bucket1/files/delta/signatures", params={"path": "nope.bin"}
        )
        assert resp.status_code == 404

    async def test_path_traversal_rejected(self, client, bucket_dir):
        resp = await client.get(
            "/api/v1/buckets/bucket1/files/delta/signatures", params={"path": "../escape"}
        )
        assert resp.status_code == 400

    async def test_disabled_feature_is_404(self, client, bucket_dir, monkeypatch):
        monkeypatch.setattr("hsync_server.api.files.delta._util.get_delta_enabled", lambda: False)
        rel = _write_base(bucket_dir, _base_bytes())
        resp = await client.get(
            "/api/v1/buckets/bucket1/files/delta/signatures", params={"path": rel}
        )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# POST /delta/signatures (download delta)
# ---------------------------------------------------------------------------


def _client_sigs(tmp_path: Path, base: bytes, block_size: int) -> list[dict]:
    base_path = tmp_path / "client-base.bin"
    base_path.write_bytes(base)
    return [s.to_dict() for s in compute_signatures(str(base_path), block_size)]


class TestPostSignatures:
    async def test_delta_true_with_instructions(self, client, bucket_dir, tmp_path):
        base = _base_bytes()
        new = bytearray(base)
        new[100:164] = b"Z" * 64  # localized change inside block 0
        rel = _write_base(bucket_dir, bytes(new))
        sigs = _client_sigs(tmp_path, base, BLOCK)
        resp = await client.post(
            "/api/v1/buckets/bucket1/files/delta/signatures",
            json={"path": rel, "block_size": BLOCK, "signatures": sigs},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["delta"] is True
        assert body["new_sha256"] == sha256(bytes(new)).hexdigest()
        assert body["instructions"]["new_size"] == len(new)
        assert body["data_url"].startswith("/api/v1/buckets/bucket1/files/delta/data/")
        ops = body["instructions"]["ops"]
        assert any(op["type"] == "copy" for op in ops)

    async def test_delta_false_when_mostly_changed(self, client, bucket_dir, tmp_path):
        base = _base_bytes(seed=1)
        new = _base_bytes(seed=2)  # completely different content
        rel = _write_base(bucket_dir, new)
        sigs = _client_sigs(tmp_path, base, BLOCK)
        resp = await client.post(
            "/api/v1/buckets/bucket1/files/delta/signatures",
            json={"path": rel, "block_size": BLOCK, "signatures": sigs},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["delta"] is False
        assert body["reason"] == "too_many_changed_blocks"

    async def test_exhausted_account_budget_refuses_with_fallback(
        self, client, bucket_dir, tmp_path, monkeypatch
    ):
        """A full per-account payload budget is a refusal (full download), not a 5xx."""
        from hsync_common.delta import TokenStoreFull

        from hsync_server.api.files.delta import signatures as sig_module

        def _full(**_kwargs):
            raise TokenStoreFull("Too many active delta tokens for this account")

        monkeypatch.setattr(sig_module.delta_token_store, "issue_from_file", _full)
        base = _base_bytes()
        new = bytearray(base)
        new[100:164] = b"Z" * 64
        rel = _write_base(bucket_dir, bytes(new))
        resp = await client.post(
            "/api/v1/buckets/bucket1/files/delta/signatures",
            json={
                "path": rel,
                "block_size": BLOCK,
                "signatures": _client_sigs(tmp_path, base, BLOCK),
            },
        )
        assert resp.status_code == 200
        assert resp.json() == {"delta": False, "reason": "delta_budget_exhausted"}
        assert not any(p.name.startswith("delta_literals") for p in tmp_path.rglob("*"))

    async def test_apply_is_idempotent_when_current_matches_new(self, client, bucket_dir, tmp_path):
        base = _base_bytes()
        new = bytearray(base)
        new[BLOCK : BLOCK + 32] = b"Z" * 32
        new = bytes(new)
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, new, tmp_path)
        # A concurrent upload already stored the delta's target content.
        (bucket_dir / "docs/big.bin").write_bytes(new)
        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["sha256"] == sha256(new).hexdigest()
        assert body["resolution"] == "already_applied"
        assert (bucket_dir / "docs/big.bin").read_bytes() == new

    async def test_json_string_vclock_is_decoded(self, client, bucket_dir, tmp_path):
        """The client sends ``vclock`` as a JSON string (same wire contract as
        the full upload form). The delta apply must decode it before the causal
        arbitration: passing the raw string makes parse_vclock return None, the
        incoming clock empty, and every delta look superseded by the stored
        version (409)."""
        from hsync_server.versions import get_version_store

        base = _base_bytes()
        new = b"changed" + base
        rel = _write_base(bucket_dir, base)
        cid = "TestClientABCDEFGHIJK"
        store = get_version_store("bucket1")
        store.record(rel, base_hash=sha256(base).hexdigest(), vclock={cid: 1})
        store.save()

        payload = _apply_multipart(base, new, tmp_path)
        meta = json.loads(payload["data"]["metadata"])
        meta["cid"] = cid
        meta["vclock"] = json.dumps({cid: 2})  # wire contract: JSON string
        payload["data"]["metadata"] = json.dumps(meta)

        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 200, resp.text
        assert resp.json()["sha256"] == sha256(new).hexdigest()
        assert (bucket_dir / "docs/big.bin").read_bytes() == new

    async def test_missing_file_is_404(self, client, bucket_dir, tmp_path):
        sigs = _client_sigs(tmp_path, _base_bytes(), BLOCK)
        resp = await client.post(
            "/api/v1/buckets/bucket1/files/delta/signatures",
            json={"path": "ghost.bin", "block_size": BLOCK, "signatures": sigs},
        )
        assert resp.status_code == 404

    async def test_invalid_block_size_is_400(self, client, bucket_dir, tmp_path):
        rel = _write_base(bucket_dir, _base_bytes())
        sigs = _client_sigs(tmp_path, _base_bytes(), BLOCK)
        resp = await client.post(
            "/api/v1/buckets/bucket1/files/delta/signatures",
            json={"path": rel, "block_size": 12345, "signatures": sigs},
        )
        assert resp.status_code == 400

    async def test_malformed_signatures_is_400(self, client, bucket_dir):
        rel = _write_base(bucket_dir, _base_bytes())
        resp = await client.post(
            "/api/v1/buckets/bucket1/files/delta/signatures",
            json={
                "path": rel,
                "block_size": BLOCK,
                "signatures": [{"index": -1, "offset": 0, "length": 1, "weak": 1, "strong": "x"}],
            },
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# GET /delta/data/{token}
# ---------------------------------------------------------------------------


async def _prepare_delta(client, bucket_dir, tmp_path, base: bytes, new: bytes) -> dict:
    rel = _write_base(bucket_dir, new)
    sigs = _client_sigs(tmp_path, base, BLOCK)
    resp = await client.post(
        "/api/v1/buckets/bucket1/files/delta/signatures",
        json={"path": rel, "block_size": BLOCK, "signatures": sigs},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["delta"] is True
    return body


class TestGetDeltaData:
    async def test_download_payload(self, client, bucket_dir, tmp_path):
        base = _base_bytes()
        new = b"HEAD" + base
        body = await _prepare_delta(client, bucket_dir, tmp_path, base, new)
        resp = await client.get(body["data_url"])
        assert resp.status_code == 200
        assert resp.headers["Content-Type"] == "application/octet-stream"
        assert len(resp.content) == body["data_size"]

    async def test_unknown_token_is_404(self, client, bucket_dir):
        resp = await client.get("/api/v1/buckets/bucket1/files/delta/data/deadbeef")
        assert resp.status_code == 404
        assert resp.json()["detail"] == "token_not_found"

    async def test_expired_token_is_410(self, client, bucket_dir, tmp_path, monkeypatch):
        base = _base_bytes()
        new = b"HEAD" + base
        body = await _prepare_delta(client, bucket_dir, tmp_path, base, new)
        token = body["data_url"].rsplit("/", 1)[-1]
        delta_token_store.lookup(token)
        monkeypatch.setattr(
            "hsync_server.api.files.delta.data.delta_token_store.is_expired",
            lambda e: True,
        )
        resp = await client.get(body["data_url"])
        assert resp.status_code == 410
        assert resp.json()["detail"] == "token_expired"

    async def test_wrong_bucket_binding_is_404(self, client, bucket_dir, tmp_path):
        base = _base_bytes()
        new = b"HEAD" + base
        body = await _prepare_delta(client, bucket_dir, tmp_path, base, new)
        other_url = body["data_url"].replace("/buckets/bucket1/", "/buckets/bucket2/")
        resp = await client.get(other_url)
        assert resp.status_code == 404

    async def test_token_is_bound_to_issuing_account(self, client, test_app, bucket_dir, tmp_path):
        """A leaked data URL is not spendable by another member of the bucket."""
        from hsync_server.auth_store import BUILTIN_ADMIN_ID, get_auth_store

        base = _base_bytes()
        new = b"HEAD" + base
        body = await _prepare_delta(client, bucket_dir, tmp_path, base, new)

        store = get_auth_store()
        other_id, other_token = store.create_account("delta-intruder", "client", None)
        other_account = store.get_account(other_id)
        assert other_account is not None
        store.grant_member("bucket1", other_account, BUILTIN_ADMIN_ID, caller_is_admin=True)

        async with AsyncClient(
            transport=ASGITransport(app=test_app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {other_token}"},
        ) as other_client:
            resp = await other_client.get(body["data_url"])

        assert resp.status_code == 404
        assert resp.json()["detail"] == "token_not_found"

    async def test_token_is_single_use(self, client, bucket_dir, tmp_path):
        base = _base_bytes()
        new = b"HEAD" + base
        body = await _prepare_delta(client, bucket_dir, tmp_path, base, new)
        first = await client.get(body["data_url"])
        assert first.status_code == 200
        second = await client.get(body["data_url"])
        assert second.status_code == 404


# ---------------------------------------------------------------------------
# POST /delta/apply (upload delta)
# ---------------------------------------------------------------------------


def _apply_multipart(
    base: bytes, new: bytes, tmp_path: Path, block_size: int = BLOCK, **meta_overrides
) -> dict:
    """Simulate the client side: compute ops/literals and build the multipart body."""
    base_path = tmp_path / "apply-base.bin"
    base_path.write_bytes(base)
    sigs = compute_signatures(str(base_path), block_size)
    ops, literals = find_matches(new, sigs, block_size)
    metadata = {
        "cid": "TestClientABCDEFGHIJK",
        "base_sha256": sha256(base).hexdigest(),
        "new_sha256": sha256(new).hexdigest(),
        "new_size": len(new),
        "block_size": block_size,
        "compressed": False,
        "payload_size": len(literals),
        "ops": [op.to_dict() for op in ops],
    }
    metadata.update(meta_overrides)
    return {
        "data": {"path": "docs/big.bin", "metadata": json.dumps(metadata)},
        "files": {"file": ("delta.bin", literals, "application/octet-stream")},
    }


class TestDeltaApply:
    async def test_successful_apply(self, client, bucket_dir, tmp_path):
        base = _base_bytes()
        new = bytearray(base)
        new[BLOCK : BLOCK + 32] = b"Q" * 32
        new += b"tail-growth"
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, bytes(new), tmp_path)
        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["sha256"] == sha256(bytes(new)).hexdigest()
        assert body["size"] == len(new)
        assert (bucket_dir / "docs/big.bin").read_bytes() == bytes(new)

    async def test_base_changed_is_409(self, client, bucket_dir, tmp_path):
        base = _base_bytes()
        new = b"changed" + base
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, new, tmp_path)
        # Someone else modifies the file before the apply lands.
        (bucket_dir / "docs/big.bin").write_bytes(_base_bytes(seed=99))
        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 409
        assert resp.json()["detail"] == "base_file_changed"

    async def test_missing_file_is_404(self, client, bucket_dir, tmp_path):
        base = _base_bytes()
        payload = _apply_multipart(base, base + b"x", tmp_path)
        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 404

    async def test_destination_deleted_mid_apply_is_409(
        self, client, bucket_dir, tmp_path, monkeypatch
    ):
        """A destination deleted mid-apply is not resurrected by the commit."""
        base = _base_bytes()
        new = bytearray(base)
        new[BLOCK : BLOCK + 32] = b"Q" * 32
        new += b"tail-growth"
        _write_base(bucket_dir, base)
        target = bucket_dir / "docs/big.bin"
        payload = _apply_multipart(base, bytes(new), tmp_path)

        from hsync_server.api.files.delta import apply as delta_apply_module
        from hsync_server.tombstones import record_deletion

        real_reconstruct = delta_apply_module.reconstruct_and_verify

        def _rebuilt_then_remove(*args, **kwargs):
            result = real_reconstruct(*args, **kwargs)
            # The destination disappears while the apply runs.
            target.unlink()
            record_deletion("bucket1", str(bucket_dir), str(target), origin_cid="testcid")
            return result

        monkeypatch.setattr(delta_apply_module, "reconstruct_and_verify", _rebuilt_then_remove)

        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 409
        assert resp.json()["detail"] == "destination_changed"
        assert not target.exists()

    async def test_ops_out_of_bounds_is_422(self, client, bucket_dir, tmp_path):
        base = _base_bytes()
        new = base + b"extra"
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, new, tmp_path)
        meta = json.loads(payload["data"]["metadata"])
        meta["ops"] = [{"type": "copy", "offset": len(base) + 5000, "length": 10, "data_offset": 0}]
        meta["new_size"] = 10
        payload["data"]["metadata"] = json.dumps(meta)
        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 422
        assert resp.json()["detail"] == "copy_op_out_of_bounds"

    async def test_coverage_mismatch_is_422(self, client, bucket_dir, tmp_path):
        base = _base_bytes()
        new = base + b"extra"
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, new, tmp_path)
        meta = json.loads(payload["data"]["metadata"])
        meta["new_size"] = 12345  # does not match the ops' total length
        payload["data"]["metadata"] = json.dumps(meta)
        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 422
        assert resp.json()["detail"] == "ops_coverage_mismatch"

    async def test_hash_mismatch_is_422(self, client, bucket_dir, tmp_path):
        base = _base_bytes()
        new = base + b"extra"
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, new, tmp_path)
        meta = json.loads(payload["data"]["metadata"])
        meta["new_sha256"] = sha256(b"different-content").hexdigest()
        payload["data"]["metadata"] = json.dumps(meta)
        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 422
        assert resp.json()["detail"] == "reconstructed_file_hash_mismatch"
        # The on-disk file must be untouched.
        assert (bucket_dir / "docs/big.bin").read_bytes() == base

    async def test_invalid_metadata_is_400(self, client, bucket_dir):
        _write_base(bucket_dir, _base_bytes())
        resp = await client.post(
            "/api/v1/buckets/bucket1/files/delta/apply",
            data={"path": "docs/big.bin", "metadata": "not-json"},
            files={"file": ("delta.bin", b"x", "application/octet-stream")},
        )
        assert resp.status_code == 400

    async def test_missing_payload_size_is_400(self, client, bucket_dir, tmp_path):
        """``payload_size`` is part of the delta-apply contract.

        Both ends report progress on that wire total, so a metadata part without
        it is a malformed request (the p2p master answers the same way).
        """
        base = _base_bytes()
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, base + b"x", tmp_path, payload_size=None)
        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 400
        assert "payload_size" in resp.text

    @pytest.mark.parametrize(
        ("override", "message"),
        [
            ({"base_sha256": "nope"}, "Invalid SHA-256 in delta metadata"),
            ({"new_size": True}, "Invalid new_size in delta metadata"),
            ({"payload_size": False}, "Invalid payload_size in delta metadata"),
            ({"ops": [{"type": "copy"}]}, "Invalid ops in delta metadata"),
        ],
    )
    async def test_invalid_instruction_fields_are_400(
        self, client, bucket_dir, tmp_path, override, message
    ):
        """The shared parser (hsync-common) names the field; the REST wording is fixed."""
        base = _base_bytes()
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, base + b"x", tmp_path, **override)
        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 400
        assert message in resp.text
        assert (bucket_dir / "docs/big.bin").read_bytes() == base

    async def test_symlink_path_is_rejected(self, client, bucket_dir):
        """A symlink path is a structural entry, not patchable content: delta
        apply must reject it (400) and leave the link untouched."""
        base = _base_bytes()
        target_rel = _write_base(bucket_dir, base, rel="docs/real.bin")
        (bucket_dir / "docs" / "link.bin").symlink_to("real.bin")

        resp = await client.post(
            "/api/v1/buckets/bucket1/files/delta/apply",
            data={
                "path": "docs/link.bin",
                "metadata": json.dumps(
                    {
                        "cid": "TestClientABCDEFGHIJK",
                        "base_sha256": sha256(base).hexdigest(),
                        "new_sha256": sha256(b"x").hexdigest(),
                        "new_size": 1,
                        "block_size": BLOCK,
                        "compressed": False,
                        "payload_size": 1,
                        "ops": [{"type": "data", "offset": 0, "length": 1, "data_offset": 0}],
                    }
                ),
            },
            files={"file": ("delta.bin", b"x", "application/octet-stream")},
        )
        assert resp.status_code == 400
        # The link is still a symlink (never turned into a regular file),
        # and the base file it points to is untouched.
        assert (bucket_dir / "docs" / "link.bin").is_symlink()
        assert (bucket_dir / target_rel).read_bytes() == base

    async def test_new_size_over_upload_cap_is_rejected(
        self, client, bucket_dir, tmp_path, monkeypatch
    ):
        """A delta declaring a new_size above the upload cap is a 400.

        Regression: without the cap, N copy ops could declare an arbitrarily
        large new_size and amplify a small request into a disk-filling write
        (the ops-coverage check alone does not bound the total size).
        """
        monkeypatch.setattr("hsync_server.api.files.delta.apply.get_max_upload_size", lambda: 100)
        base = _base_bytes()
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, base + b"extra", tmp_path)
        meta = json.loads(payload["data"]["metadata"])
        meta["new_size"] = 101  # one byte over the patched cap
        payload["data"]["metadata"] = json.dumps(meta)

        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)

        assert resp.status_code == 400
        assert "maximum allowed size" in resp.json()["message"]
        # The base file is untouched and no partial artifact is left behind.
        assert (bucket_dir / "docs/big.bin").read_bytes() == base

    async def test_disk_full_returns_507(self, client, bucket_dir, tmp_path):
        """A delta that breaks the free-space reserve is 507, not a 500.

        Regression: `ensure_disk_space` raises `InsufficientStorageError`
        (507); it must be re-raised as-is, matching the full-upload contract,
        instead of being wrapped into an opaque 500.
        """
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        base = _base_bytes()
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, base + b"extra", tmp_path)

        with (
            patch(
                "hsync_server.api.limits.get_settings",
                return_value=SimpleNamespace(min_free_disk_space=10**18),
            ),
            patch("hsync_common.disk.disk_usage", return_value=MagicMock(free=0)),
        ):
            resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)

        assert resp.status_code == 507
        assert "HSYNC-4004" in resp.text
        assert (bucket_dir / "docs/big.bin").read_bytes() == base

    async def test_invalid_compressed_payload_leaves_no_decompressed_temp(
        self, client, bucket_dir, tmp_path
    ):
        """Regression: a rejected compressed literal must not leak its partial
        ``.decompressed`` sibling into the bucket (the pre-refactor cleanup
        removed it; the extracted helper must too)."""
        bad_frame = b"not-a-zstd-frame"
        base = _base_bytes()
        new = bytearray(base)
        new[BLOCK : BLOCK + 32] = b"Q" * 32
        _write_base(bucket_dir, base)
        payload = _apply_multipart(
            base, bytes(new), tmp_path, compressed=True, payload_size=len(bad_frame)
        )
        payload["files"]["file"] = ("delta.bin", bad_frame, "application/octet-stream")

        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)

        assert resp.status_code == 400
        assert list(bucket_dir.rglob("*.decompressed")) == []

    async def test_conflict_lost_copy_has_no_part_suffix(self, client, bucket_dir, tmp_path):
        """Regression: the conflict-lost copy must be named from the FINAL
        path (ADR-0021). The old code passed the temporary ``.delta.part``
        path, producing ``<stem>.delta_conflicted_copy_....part`` — a name
        ending in ``.part`` that the sync engine treats as an internal
        artifact and never lists or syncs (the losing content was silently
        unreachable)."""
        from hsync_server.versions import get_version_store

        # Pick deterministic contents where the DISK content wins the hash
        # tie-break (conflict_download → conflict_lost). Loop over seeds is
        # stable: SHA-256 is a pure function of the bytes.
        disk_content = None
        incoming_content = None
        for seed in range(64):
            candidate = _base_bytes(seed=seed)
            edited = bytearray(candidate)
            edited[BLOCK : BLOCK + 32] = b"X" * 32
            edited = bytes(edited)
            if sha256(candidate).hexdigest() > sha256(edited).hexdigest():
                disk_content, incoming_content = candidate, edited
                break
        assert disk_content is not None, "no deterministic tie-break pair found"

        rel = _write_base(bucket_dir, disk_content)

        # Register the stored version with a clock concurrent with the
        # incoming one ({A:1} vs the client's {B:1}): neither dominates, so
        # arbitration falls through to the deterministic hash tie-break.
        store = get_version_store("bucket1")
        store.record(
            rel,
            base_hash=sha256(disk_content).hexdigest(),
            vclock={"TestClientA1234567890": 1},
        )
        store.save()

        payload = _apply_multipart(disk_content, incoming_content, tmp_path)
        meta = json.loads(payload["data"]["metadata"])
        meta["cid"] = "TestClientB1234567890"
        meta["vclock"] = {"TestClientB1234567890": 1}
        payload["data"]["metadata"] = json.dumps(meta)
        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)
        assert resp.status_code == 409

        conflicted = [p.name for p in bucket_dir.glob("docs/big_conflicted_copy_*")]
        assert conflicted, "no conflicted copy written"
        name = conflicted[0]
        assert not name.endswith(".part"), f"conflicted copy name is an internal artifact: {name}"
        assert name.endswith(".bin"), f"canonical extension lost (ADR-0021): {name}"
        # The winner (disk content) is untouched.
        assert (bucket_dir / rel).read_bytes() == disk_content


# ---------------------------------------------------------------------------
# Full round-trips through the wire
# ---------------------------------------------------------------------------


class TestRoundTrips:
    async def test_upload_delta_roundtrip(self, client, bucket_dir, tmp_path):
        """GET signatures → client computes delta → POST apply → file updated."""
        base = _base_bytes()
        rel = _write_base(bucket_dir, base)
        resp = await client.get(
            "/api/v1/buckets/bucket1/files/delta/signatures", params={"path": rel}
        )
        assert resp.status_code == 200
        sig_body = resp.json()
        assert sig_body["sha256"] == sha256(base).hexdigest()  # early-out check passes

        new = bytearray(base)
        new[50:110] = b"M" * 60
        new.extend(b"GROW")
        sigs = [BlockSignature(**s) for s in sig_body["signatures"]]
        ops, literals = find_matches(bytes(new), sigs, sig_body["block_size"])
        metadata = {
            "cid": "TestClientABCDEFGHIJK",
            "base_sha256": sig_body["sha256"],
            "new_sha256": sha256(bytes(new)).hexdigest(),
            "new_size": len(new),
            "block_size": sig_body["block_size"],
            "compressed": False,
            "payload_size": len(literals),
            "ops": [op.to_dict() for op in ops],
        }
        resp = await client.post(
            "/api/v1/buckets/bucket1/files/delta/apply",
            data={"path": rel, "metadata": json.dumps(metadata)},
            files={"file": ("delta.bin", literals, "application/octet-stream")},
        )
        assert resp.status_code == 200
        assert (bucket_dir / rel).read_bytes() == bytes(new)
        # The literal payload is far smaller than the whole file.
        assert len(literals) < len(new) // 4

    async def test_download_delta_roundtrip(self, client, bucket_dir, tmp_path):
        """POST signatures → GET data → client rebuilds byte-identical file."""
        base = _base_bytes()
        new = bytearray(base)
        new[BLOCK * 2 : BLOCK * 2 + 128] = b"D" * 128
        rel = _write_base(bucket_dir, bytes(new))

        client_base = tmp_path / "local-base.bin"
        client_base.write_bytes(base)
        sigs = [s.to_dict() for s in compute_signatures(str(client_base), BLOCK)]
        resp = await client.post(
            "/api/v1/buckets/bucket1/files/delta/signatures",
            json={"path": rel, "block_size": BLOCK, "signatures": sigs},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["delta"] is True

        payload_resp = await client.get(body["data_url"])
        assert payload_resp.status_code == 200

        ops = [
            DeltaOp(
                type=o["type"],
                offset=o["offset"],
                length=o["length"],
                data_offset=o["data_offset"],
            )
            for o in body["instructions"]["ops"]
        ]
        out = tmp_path / "rebuilt.bin"
        apply_delta(str(client_base), ops, payload_resp.content, str(out))
        assert out.read_bytes() == bytes(new)
        assert sha256(out.read_bytes()).hexdigest() == body["new_sha256"]


# ---------------------------------------------------------------------------
# Concurrency: per-file lock serializes concurrent applies
# ---------------------------------------------------------------------------


class TestConcurrency:
    async def test_concurrent_applies_serialized(self, client, bucket_dir):
        """Two concurrent delta applies on the same file must be serialized."""
        import asyncio

        base = _base_bytes()
        rel = _write_base(bucket_dir, base)

        # Get signatures once (both applies will use the same base)
        resp = await client.get(
            "/api/v1/buckets/bucket1/files/delta/signatures", params={"path": rel}
        )
        assert resp.status_code == 200
        sig_body = resp.json()

        new1 = bytearray(base)
        new1[50:110] = b"A" * 60
        sigs = [BlockSignature(**s) for s in sig_body["signatures"]]
        ops1, literals1 = find_matches(bytes(new1), sigs, sig_body["block_size"])
        metadata1 = {
            "cid": "TestClientXY1k1234567",
            "base_sha256": sig_body["sha256"],
            "new_sha256": sha256(bytes(new1)).hexdigest(),
            "new_size": len(new1),
            "block_size": sig_body["block_size"],
            "compressed": False,
            "payload_size": len(literals1),
            "ops": [op.to_dict() for op in ops1],
        }

        new2 = bytearray(base)
        new2[50:110] = b"B" * 60
        ops2, literals2 = find_matches(bytes(new2), sigs, sig_body["block_size"])
        metadata2 = {
            "cid": "TestClientBDFHJKMNPR2",
            "base_sha256": sig_body["sha256"],
            "new_sha256": sha256(bytes(new2)).hexdigest(),
            "new_size": len(new2),
            "block_size": sig_body["block_size"],
            "compressed": False,
            "payload_size": len(literals2),
            "ops": [op.to_dict() for op in ops2],
        }

        # Launch both applies concurrently
        async def apply_delta_req(metadata, literals):
            return await client.post(
                "/api/v1/buckets/bucket1/files/delta/apply",
                data={"path": rel, "metadata": json.dumps(metadata)},
                files={"file": ("delta.bin", literals, "application/octet-stream")},
            )

        results = await asyncio.gather(
            apply_delta_req(metadata1, literals1),
            apply_delta_req(metadata2, literals2),
        )

        # Both requests should complete (one succeeds, one gets 409)
        statuses = sorted([r.status_code for r in results])
        assert statuses == [200, 409], f"Expected one success and one conflict, got {statuses}"

        # The final file should be one of the two modifications (not corrupted)
        final_content = (bucket_dir / rel).read_bytes()
        assert final_content in (bytes(new1), bytes(new2)), (
            "File content should be one of the two modifications"
        )


class TestDeltaStagingGuards:
    """The literal/decompression staging is reserved as it grows (audit finding)."""

    async def test_the_literal_is_reserved_while_written(
        self, client, bucket_dir, tmp_path, monkeypatch
    ):
        import hsync_server.api.files.delta.apply as apply_mod

        base = _base_bytes()
        new = random.randbytes(BLOCK * 2)  # unrelated: the payload is literal bytes
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, new, tmp_path)

        monkeypatch.setattr(apply_mod, "STAGING_SPACE_CHECK_BYTES", 2048)
        calls: list[int] = []
        monkeypatch.setattr(apply_mod, "ensure_disk_space", calls.append)

        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)

        assert resp.status_code == 200
        # Preflight and post-park reserve the rebuild output; the calls in
        # between reserve the literal as it grows.
        assert calls[0] == len(new)
        assert calls[-1] == len(new)
        assert sum(calls[1:-1]) >= len(new)

    async def test_a_refused_literal_gap_leaves_no_staging_files(
        self, client, bucket_dir, tmp_path, monkeypatch
    ):
        import hsync_server.api.files.delta.apply as apply_mod
        from hsync_server.exceptions import InsufficientStorageError

        base = _base_bytes()
        new = random.randbytes(BLOCK * 2)
        _write_base(bucket_dir, base)
        payload = _apply_multipart(base, new, tmp_path)

        monkeypatch.setattr(apply_mod, "STAGING_SPACE_CHECK_BYTES", 2048)
        original = apply_mod.ensure_disk_space
        calls = {"n": 0}

        def refuse(incoming: int) -> None:
            calls["n"] += 1
            if calls["n"] == 2:  # the first literal slab (call 1 is the preflight)
                raise InsufficientStorageError(message="Insufficient storage: test")
            original(incoming)

        monkeypatch.setattr(apply_mod, "ensure_disk_space", refuse)

        resp = await client.post("/api/v1/buckets/bucket1/files/delta/apply", **payload)

        assert resp.status_code == 507
        leftovers = [
            path.name
            for path in bucket_dir.rglob("*")
            if ".hsync-delta-lit-" in path.name
            or path.name.endswith(".decompressed")
            or path.name.endswith(".delta.part")
        ]
        assert leftovers == []

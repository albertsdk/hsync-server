# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""A REST change may not be signed with the CID of another account's live session."""

import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from hsync_server.api.connection_manager import ConnectionEntry, bucket_manager
from hsync_server.auth import AuthContext

CID = "TestClientX1234567890"
CONTENT = b"content"
DIGEST = hashlib.sha256(CONTENT).hexdigest()
FILES = "/api/v1/buckets/shared/files"


@pytest.fixture
def bucket(temp_buckets_dir):
    root = Path(temp_buckets_dir) / "shared"
    root.mkdir()
    (root / "f.txt").write_bytes(CONTENT)
    return root


@pytest.fixture
def session(monkeypatch):
    """Another account's device, connected to the bucket with ``CID``."""
    monkeypatch.setattr(bucket_manager, "buckets", {})
    entry = ConnectionEntry(
        websocket=AsyncMock(),
        ctx=AuthContext(id="someone-else", name="x", role="client", key_generation=1),
        bucket="shared",
        device_name="their-laptop",
        address="127.0.0.1",
        connected_at=0.0,
    )
    bucket_manager.get_manager("shared").active_connections[CID] = entry
    return entry


def _requests(cid: str) -> dict[str, dict]:
    """One request per endpoint that takes the author's CID."""
    delta = {
        "cid": cid,
        "base_sha256": DIGEST,
        "new_sha256": DIGEST,
        "new_size": len(CONTENT),
        "block_size": 4096,
        "compressed": False,
        "payload_size": len(CONTENT),
        "ops": [{"type": "data", "offset": 0, "length": len(CONTENT), "data_offset": 0}],
    }
    return {
        "upload": {
            "method": "POST",
            "url": FILES,
            "files": {"file": ("new.txt", CONTENT)},
            "data": {"cid": cid, "sha256sum": DIGEST},
        },
        "delete": {"method": "DELETE", "url": FILES, "data": {"cid": cid, "filename": "f.txt"}},
        "rename": {
            "method": "PATCH",
            "url": FILES,
            "params": {"src": "f.txt", "dst": "g.txt", "cid": cid},
        },
        "permissions": {
            "method": "PATCH",
            "url": f"{FILES}/permissions",
            "params": {"filename": "f.txt", "permissions": "600", "cid": cid},
        },
        "symlink": {
            "method": "POST",
            "url": "/api/v1/buckets/shared/symlinks",
            "params": {"path": "link", "target": "f.txt", "cid": cid},
        },
        "delta": {
            "method": "POST",
            "url": f"{FILES}/delta/apply",
            "files": {"file": ("delta.bin", CONTENT)},
            "data": {"path": "f.txt", "metadata": json.dumps(delta)},
        },
    }


OPERATIONS = list(_requests(CID))


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", OPERATIONS)
async def test_another_accounts_session_cid_is_refused(client, bucket, session, operation):
    """Its owner is the one device the event skips: it would miss the change."""
    response = await client.request(**_requests(CID)[operation])

    assert response.status_code == 409, response.text
    assert "another account" in response.text
    assert [p.name for p in bucket.iterdir()] == ["f.txt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", OPERATIONS)
async def test_a_malformed_cid_is_refused(client, bucket, operation):
    response = await client.request(**_requests("not a cid")[operation])

    assert response.status_code == 400, response.text
    assert [p.name for p in bucket.iterdir()] == ["f.txt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["upload", "delete", "rename", "permissions", "symlink"])
async def test_the_callers_own_session_cid_is_accepted(client, bucket, session, operation):
    from hsync_server.auth_store import get_auth_store

    own = next(a for a in get_auth_store().list_accounts() if a.role == "admin")
    session.ctx = AuthContext(id=own.id, name=own.name, role="admin", key_generation=1)

    response = await client.request(**_requests(CID)[operation])

    assert response.status_code < 300, response.text

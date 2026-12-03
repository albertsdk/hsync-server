# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Guards the temporary storage roots the in-process suite depends on.

Every server module binds ``get_state_dir``/``get_buckets_path`` with
``from hsync_server.config import ...``, so patching ``hsync_server.config``
alone left ``hsync_server.history`` resolving the repository's real state dir and
the suite preserved its versions into ``<repo>/state/history`` (17 test buckets,
40 MB) while the run stayed green. These tests fail when a module resolves a
repository path again.

Consumers: hsync-server maintainers (isolation regression guard).
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from pathlib import Path
from types import ModuleType

from hsync_common.constants import HISTORY_DIRNAME
from httpx import AsyncClient

# Imported at collection time — before the autouse isolation fixture runs — the
# same way the rest of the suite imports them, so these modules hold the binding
# the fixture has to replace. A lazy import inside a test would bind the already
# patched accessor and hide the leak. ``config`` is always read through the module
# (never imported by value) so the tests see the fixture's replacement.
from hsync_server import config, history, history_maintenance, state_maintenance, versions

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_STATE_DIR = REPO_ROOT / "state"
ACCESSORS = ("get_state_dir", "get_buckets_path")
# Modules that alias a config accessor by name; the sweep below covers whatever
# else the session has loaded.
ALIAS_MODULES = (history, history_maintenance, state_maintenance, versions)


def _is_repo_path(resolved: Path) -> bool:
    """True when *resolved* lives inside this repository."""
    return resolved == REPO_ROOT or REPO_ROOT in resolved.parents


def _leaked(modules: Iterable[ModuleType]) -> list[str]:
    """Return ``module.attr`` for every alias resolving a repository path."""
    leaked: list[str] = []
    for module in modules:
        for attr in ACCESSORS:
            accessor = getattr(module, attr, None)
            if not callable(accessor):
                continue
            if _is_repo_path(Path(accessor())):
                leaked.append(f"{module.__name__}.{attr}")
    return leaked


def test_the_alias_modules_resolve_a_temporary_root():
    """The isolation must reach the modules that import the accessors by name."""
    assert _leaked(ALIAS_MODULES) == []


def test_no_loaded_module_resolves_the_repository_roots():
    """Whatever else the session imported stays isolated as well."""
    server_modules = [
        module
        for name, module in sorted(sys.modules.items())
        if name == "hsync_server" or name.startswith("hsync_server.")
    ]
    assert _leaked(server_modules) == []


def _entry_count(path: Path) -> int:
    """Return the number of entries in *path*, 0 when it does not exist."""
    return len(list(path.iterdir())) if path.is_dir() else 0


async def test_delete_preserves_the_file_only_under_the_temporary_state_dir(
    client: AsyncClient, temp_buckets_dir: str
):
    """A delete preserves the bytes in the isolated state dir, never in the repo."""
    bucket = "isolationbucket"
    bucket_path = Path(temp_buckets_dir) / bucket
    bucket_path.mkdir()
    target = bucket_path / "keep.txt"
    target.write_text("delete me", encoding="utf-8")
    # A leftover from an older, unisolated run must not decide this test: compare
    # the repository store against itself.
    real_entries = _entry_count(REAL_STATE_DIR / HISTORY_DIRNAME / bucket)

    response = await client.request(
        "DELETE",
        f"/api/v1/buckets/{bucket}/files",
        data={"cid": "TestIsolationCid123456", "filename": target.name},
    )

    assert response.status_code == 200
    assert not target.exists()

    preserved = Path(config.get_state_dir()) / HISTORY_DIRNAME / bucket
    assert preserved.is_dir(), "the delete must preserve the bytes (ADR-0057)"
    entries = list(preserved.iterdir())
    assert len(entries) == 1
    payloads = [path for path in entries[0].rglob("*") if path.is_file()]
    assert any(path.read_text(encoding="utf-8") == "delete me" for path in payloads)

    assert _entry_count(REAL_STATE_DIR / HISTORY_DIRNAME / bucket) == real_entries

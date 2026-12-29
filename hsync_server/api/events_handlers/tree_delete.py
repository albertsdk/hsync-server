# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Removal of the tree a directory ``deleted`` event names.

The event lists what its sender knew under the directory (``Dir.files``). A
listed entry the sender's knowledge covers is deleted, with its history entry
and tombstone; anything else is newer than, or unrelated to, what the sender saw
and stays, together with its parent directories (ADR-0003).

Consumer: ``hsync_server.api.events_handlers.handlers``.
"""

import asyncio
import os
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from hsync_common.constants import HSYNCKEEP_FILENAME
from hsync_common.deletions import deletion_covers
from hsync_common.models.file import File
from hsync_common.models.version import parse_version_info, relpath_in_bucket
from hsync_common.path_validation import is_internal_name

from hsync_server.file_lock_manager import path_lock
from hsync_server.maintenance import delete_path_state
from hsync_server.versions import server_version_info


@dataclass(frozen=True, slots=True)
class TreeRemoval:
    """What a directory deletion left behind."""

    kept: list[str]  # absolute paths of the files and links that stay


def _is_expendable(name: str) -> bool:
    """Sentinels and engine artifacts hold nothing a peer could miss."""
    return name == HSYNCKEEP_FILENAME or is_internal_name(name)


def _entries(directory: str) -> list[str]:
    """Every file and link under *directory*, links never followed."""
    found: list[str] = []
    for root, dirs, files in os.walk(directory):
        links = [name for name in dirs if os.path.islink(os.path.join(root, name))]
        found.extend(os.path.join(root, name) for name in [*files, *links])
    return found


def _delete_if_covered(bucket: str, bucket_dir: str, path: str, entry: File, cid: str) -> bool:
    """Delete *path* when *entry* covers it; return whether it is gone. Blocking."""
    if not os.path.islink(path):
        current = File.get(path)
        if current is None:
            return not os.path.lexists(path)
        stored = server_version_info(bucket, bucket_dir, path)
        listed = parse_version_info(entry.version) if entry.version else None
        if not deletion_covers(
            entry.sha256sum,
            listed["vclock"] if listed else None,
            current.sha256sum,
            stored["vclock"] if stored else None,
        ):
            return False
    delete_path_state(
        bucket, path, bucket_dir=bucket_dir, cid=cid, sha256sum=entry.sha256sum or None
    )
    return True


def _remove_emptied(directory: str, kept: list[str]) -> None:
    """Remove the directories of *directory* that hold nothing kept. Blocking."""
    holding = {str(parent) for path in kept for parent in Path(path).parents}
    for root, _dirs, files in os.walk(directory, topdown=False):
        if root in holding:
            continue
        for name in files:
            if _is_expendable(name):
                Path(root, name).unlink(missing_ok=True)
        # A file that landed meanwhile keeps its directory.
        with suppress(OSError):
            os.rmdir(root)


async def remove_tree(
    bucket: str, bucket_dir: str, directory: str, listed: list[File], cid: str
) -> TreeRemoval:
    """Delete what *listed* covers under *directory* and the directories emptied.

    The caller holds the tree-delete window open, so no writer materialises an
    entry meanwhile.
    """
    by_path = {str(entry.filepath).strip("/"): entry for entry in listed}
    kept: list[str] = []
    for path in await asyncio.to_thread(_entries, directory):
        if _is_expendable(os.path.basename(path)):
            continue
        entry = by_path.get(relpath_in_bucket(path, bucket_dir) or "")
        if entry is None:
            kept.append(path)
            continue
        async with path_lock(path):
            removed = await asyncio.to_thread(
                _delete_if_covered, bucket, bucket_dir, path, entry, cid
            )
        if not removed:
            kept.append(path)
    await asyncio.to_thread(_remove_emptied, directory, kept)
    return TreeRemoval(kept=kept)

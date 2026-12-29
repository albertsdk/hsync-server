# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
WebSocket event handlers for HSYNC Server.

This module provides handler functions for different event types:
- handle_added_event: Create new files/directories
- handle_modified_event: Update existing files/directories
- handle_deleted_event: Remove files/directories
- handle_renamed_event: Rename/move files or directories
- handle_symlink_event: Create or update symbolic links
"""

import asyncio
from os import readlink, rename
from pathlib import Path
from typing import Any

from hsync_common.deletions import begin_tree_delete, covered_by_tree_delete, end_tree_delete
from hsync_common.hashing import content_digest_matches
from hsync_common.models.dir import Dir
from hsync_common.models.event import Event, EventName
from hsync_common.models.file import File
from hsync_common.models.symlink import Symlink
from hsync_common.models.version import (
    VClockOrder,
    compare_vclocks,
    parse_version_info,
    relpath_in_bucket,
)
from hsync_common.path_validation import is_safe_symlink_target, links_stay_confined
from hsync_common.symlink_fs import SymlinkResult
from loguru import logger as log

from hsync_server.api.connection_manager import bucket_manager
from hsync_server.api.events_handlers.tree_delete import remove_tree
from hsync_server.api.events_handlers.validation import (
    is_path_within_bucket,
)
from hsync_server.api.file_utils import (
    cleanup_empty_dir,
    ensure_sentinel_in_dir,
    is_sentinel_file,
)
from hsync_server.api.fs_metadata import set_directory_permissions
from hsync_server.constants import ActionLabel
from hsync_server.file_lock_manager import path_lock
from hsync_server.hashes import del_sha256_hash
from hsync_server.maintenance import delete_path_state, replace_with_symlink
from hsync_server.tombstones import (
    clear_deletion,
    record_deletion_tree,
    record_path_deletion,
    supersede_deletion,
    supersede_deletion_tree,
)
from hsync_server.versions import (
    clear_version,
    get_server_cid,
    move_version,
    move_version_prefix,
    server_version_info,
)

# ---------------------------------------------------------------------------
# Shared validation helpers (DRY: replaces 8 duplicated path-validation blocks)
# ---------------------------------------------------------------------------


def _validate_path(path: str | None, bucket_dir: str, *, allow_root: bool = True) -> bool:
    """Return False when *path* is missing or escapes *bucket_dir*, logging the attempt."""
    if path is None or not is_path_within_bucket(path, bucket_dir, allow_root=allow_root):
        log.warning(f"{ActionLabel.SECURITY} Rejected path traversal attempt: {path!r}")
        return False
    return True


def _drop_inside_tree_delete(path: str) -> bool:
    """True when *path* sits inside a subtree a recursive delete is removing.

    Materialising it would recreate content the deleting peer asked to remove:
    the ``rmtree`` would fail with ``ENOTEMPTY`` and the tree would stay half
    present. A dropped event is recovered by the reconcile of either side, after
    the removal completed.
    """
    if not covered_by_tree_delete(path):
        return False
    log.debug(f"[TREE-DELETE] Dropped a write inside an in-flight delete: {path}")
    return True


async def _deletes_unseen_version(bucket: str, bucket_dir: str, file: File) -> bool:
    """True when the bucket holds a version of *file* its deleter never saw.

    The event carries the version the device deleted (content hash and clock). A
    newer upload wins over it (add-wins, ADR-0003): the device downloads that
    version on its next reconcile. An event that names no version, or a path
    without a recorded one, gives nothing to compare and the deletion stands.
    """
    path = file.filepath or ""
    deleted = parse_version_info(file.version) if file.version else None
    stored = server_version_info(bucket, bucket_dir, path)
    if not deleted or not deleted["vclock"] or not stored or Path(path).is_symlink():
        return False
    if compare_vclocks(stored["vclock"], deleted["vclock"]) in (
        VClockOrder.dominated,
        VClockOrder.equal,
    ):
        return False
    current = await asyncio.to_thread(File.get, path)
    if current is None:
        return False
    if not content_digest_matches(file.sha256sum or "", current.sha256sum):
        return True
    # An upload may have landed while the file was hashed off the event loop.
    return server_version_info(bucket, bucket_dir, path) != stored


def _remove_entry(
    bucket: str,
    bucket_dir: str,
    path: str,
    *,
    sha256sum: str | None,
    cid: str,
) -> bool:
    """Remove one non-directory entry (a file or a link) and book its deletion.

    Shared by the file branch and by a directory-shaped event that names a
    symlink: a link is an entry, never a tree. Returns True when the entry was
    present, so each caller logs the outcome with its own label. An absent entry
    still gets its tombstone. Blocking: run on a worker thread under
    ``path_lock``.
    """
    entry = Path(path)
    present = entry.is_symlink() or entry.exists()
    if present:
        delete_path_state(bucket, path, bucket_dir=bucket_dir, cid=cid, sha256sum=sha256sum or None)
        parent = str(entry.parent)
        if is_sentinel_file(path):
            cleanup_empty_dir(parent, bucket_root=bucket_dir)
        else:
            ensure_sentinel_in_dir(parent)
        return True
    del_sha256_hash(path)
    # Causal tombstone (ADR-0003): inherit the stored version clock for the path
    # and tick it by the deleting peer.
    if record_path_deletion(bucket, bucket_dir, path, sha256sum=sha256sum, cid=cid):
        # Drop the causal version entry so a re-created path starts fresh.
        clear_version(bucket, bucket_dir, path)
    return False


async def _advertise_kept(bucket: str, bucket_dir: str, kept: list[str]) -> None:
    """Re-announce the entries a directory deletion left, to every device."""
    manager = bucket_manager.get_manager(bucket)
    for path in kept:
        if Path(path).is_symlink():
            link = Symlink(filepath=path, target=readlink(path))
            event = Event(get_server_cid(), bucket_dir, bucket, EventName.symlink, link)
        else:
            file_obj = await asyncio.to_thread(File.get, path)
            if file_obj is None:
                continue
            file_obj.version = server_version_info(bucket, bucket_dir, path)
            event = Event(get_server_cid(), bucket_dir, bucket, EventName.added, file_obj)
        await manager.send_message(event)


# ---------------------------------------------------------------------------
# Shared create-or-modify handler (DRY: added + modified were ~90% identical)
# ---------------------------------------------------------------------------


async def _handle_create_or_modify(
    src: dict[str, Any] | None,
    bucket_dir: str,
    bucket: str,
    cid: str,
    event_name: EventName,
    *,
    create_dir: bool = False,
) -> Event | None:
    """Common logic for ``added`` and ``modified`` events."""
    if not src:
        return None

    label = ActionLabel.CREATE if create_dir else ActionLabel.MODIFY
    verb = "Added" if create_dir else "Modified"

    if "path" in src:
        dir_obj = Dir.from_dict(src, bucket_dir)
        if not _validate_path(dir_obj.path, bucket_dir):
            return None
        if dir_obj.path and _drop_inside_tree_delete(dir_obj.path):
            return None
        if dir_obj.path and dir_obj.permissions:
            log.info(f'{label} {verb} dir "{dir_obj.path}" (CID: {cid})')
            if create_dir:
                Path(dir_obj.path).mkdir(parents=True, exist_ok=True)
            await set_directory_permissions(dir_obj.path, dir_obj.permissions)
            return Event(cid, bucket_dir, bucket, event_name, dir_obj)

    elif "filepath" in src:
        file_obj = File.from_dict(src, bucket_dir, False)
        filepath = file_obj.filepath
        if filepath is None or not _validate_path(filepath, bucket_dir):
            return None
        if _drop_inside_tree_delete(filepath):
            return None
        log.info(f'{label} {verb} file "{filepath}" (CID: {cid})')
        # A (re-)created file invalidates any prior deletion marker so peers
        # do not delete the freshly added file on their next full sync.
        if not is_sentinel_file(filepath):
            clear_deletion(bucket, bucket_dir, filepath)
        return Event(cid, bucket_dir, bucket, event_name, file_obj)

    return None


# ---------------------------------------------------------------------------
# Public event handlers
# ---------------------------------------------------------------------------


async def handle_added_event(
    src: dict[str, Any] | None,
    bucket_dir: str,
    bucket: str,
    cid: str,
) -> Event | None:
    """Handle 'added' events — create new files/directories."""
    return await _handle_create_or_modify(
        src,
        bucket_dir,
        bucket,
        cid,
        EventName.added,
        create_dir=True,
    )


async def handle_modified_event(
    src: dict[str, Any] | None,
    bucket_dir: str,
    bucket: str,
    cid: str,
) -> Event | None:
    """Handle 'modified' events — update existing files/directories."""
    return await _handle_create_or_modify(
        src,
        bucket_dir,
        bucket,
        cid,
        EventName.modified,
        create_dir=False,
    )


async def handle_deleted_event(
    src: dict[str, Any] | None,
    bucket_dir: str,
    bucket: str,
    cid: str,
) -> Event | None:
    """
    Handle 'deleted' events - remove files/directories.

    Args:
        src: Source object data from the event.
        bucket_dir: Full path to the bucket directory.
        bucket: Bucket name.
        cid: Client ID.

    Returns:
        Event object if successful, None otherwise.
    """
    if not src:
        return None

    if "path" in src:
        dir_obj = Dir.from_dict(src, bucket_dir)
        listed = dir_obj.files
        if listed is None:
            raise ValueError("A directory 'deleted' event must carry 'files'")
        # allow_root=False rejects an attempt to remove the bucket directory itself
        if not _validate_path(dir_obj.path, bucket_dir, allow_root=False):
            return None
        if dir_obj.path:
            entry = Path(dir_obj.path)
            if entry.is_symlink():
                # A dir-symlink is a LINK, not a tree, so the entry is unlinked
                # exactly as the client and the p2p master apply this event. The
                # producer cannot tell the two shapes apart — the watcher reports
                # the removal of a link as a directory event, and by then the
                # entry itself is gone — so the tolerance belongs here.
                async with path_lock(dir_obj.path):
                    removed = await asyncio.to_thread(
                        _remove_entry, bucket, bucket_dir, dir_obj.path, sha256sum=None, cid=cid
                    )
                if removed:
                    log.info(f'{ActionLabel.DELETE} Deleted link "{dir_obj.path}" (CID: {cid})')
                else:
                    log.debug(
                        f'{ActionLabel.DELETE} Link: "{dir_obj.path}" vanished before removal.'
                    )
            elif not entry.exists():
                log.warning(f'{ActionLabel.DELETE} Dir: "{dir_obj.path}" not found.')
            else:
                # The delete window is opened FIRST: writers (upload, delta,
                # rename destination, events) consult the same registry and are
                # refused while it is open, so the walk cannot race a newly
                # published descendant.
                directory = dir_obj.path
                begin_tree_delete(directory)
                try:
                    removal = await remove_tree(bucket, bucket_dir, directory, listed, cid)
                finally:
                    end_tree_delete(directory)
                if removal.kept:
                    kept = {relpath_in_bucket(path, bucket_dir) for path in removal.kept}
                    # Receivers apply the list too: it must not name what stays.
                    dir_obj.files = [item for item in listed if item.filepath not in kept]
                    log.info(
                        f'{ActionLabel.SKIP} Kept {len(removal.kept)} file(s) under "{directory}" '
                        f"the deleting device had not seen (CID: {cid})"
                    )
                    await _advertise_kept(bucket, bucket_dir, removal.kept)
                else:
                    log.info(f'{ActionLabel.DELETE} Deleted dir "{directory}" (CID: {cid})')
            return Event(cid, bucket_dir, bucket, EventName.deleted, dir_obj)

    elif "filepath" in src:
        file_obj = File.from_dict(src, bucket_dir, False)
        if not _validate_path(file_obj.filepath, bucket_dir):
            return None
        if file_obj.filepath:
            async with path_lock(file_obj.filepath):
                if await _deletes_unseen_version(bucket, bucket_dir, file_obj):
                    log.info(
                        f'{ActionLabel.SKIP} Kept "{file_obj.filepath}": the deleting device '
                        f"had not seen this version (CID: {cid})"
                    )
                    return None
                # A symlink entry exists even when its target does not:
                # ``exists()`` follows the link, so a dangling one must still be
                # unlinked here (the REST endpoint shares the rule).
                removed = await asyncio.to_thread(
                    _remove_entry,
                    bucket,
                    bucket_dir,
                    file_obj.filepath,
                    sha256sum=file_obj.sha256sum,
                    cid=cid,
                )
            if removed:
                log.info(f'{ActionLabel.DELETE} Deleted file "{file_obj.filepath}" (CID: {cid})')
            else:
                log.warning(f'{ActionLabel.DELETE} File: "{file_obj.filepath}" not found.')
            return Event(cid, bucket_dir, bucket, EventName.deleted, file_obj)

    return None


async def handle_renamed_event(
    src: dict[str, Any] | None,
    dst: dict[str, Any] | None,
    bucket_dir: str,
    bucket: str,
    cid: str,
) -> Event | None:
    """
    Handle 'renamed' events - rename/move files or directories.

    Args:
        src: Source object data from the event.
        dst: Destination object data from the event.
        bucket_dir: Full path to the bucket directory.
        bucket: Bucket name.
        cid: Client ID.

    Returns:
        Event object if successful, None otherwise.
    """
    if not src or not dst:
        return None

    if src.get("path"):
        return _handle_dir_rename(src, dst, bucket_dir, bucket, cid)
    if src.get("filepath"):
        return _handle_file_rename(src, dst, bucket_dir, bucket, cid)
    return None


def _handle_dir_rename(
    src: dict[str, Any], dst: dict[str, Any], bucket_dir: str, bucket: str, cid: str
) -> Event | None:
    """Apply a directory rename event; None when it is redundant or rejected."""
    src_dir = Dir.from_dict(src, bucket_dir)
    dst_dir = Dir.from_dict(dst, bucket_dir)
    if not _validate_path(src_dir.path, bucket_dir):
        return None
    if not _validate_path(dst_dir.path, bucket_dir):
        return None
    if not (src_dir.path and dst_dir.path):
        return None
    if not links_stay_confined(Path(src_dir.path), Path(dst_dir.path), bucket_dir):
        log.warning(
            f"{ActionLabel.SECURITY} Refused directory move {src_dir.path!r} -> "
            f"{dst_dir.path!r}: a link inside would resolve outside the bucket (CID: {cid})"
        )
        return None
    try:
        rename(src_dir.path, dst_dir.path)
    except FileNotFoundError:
        # A move is reported for a directory *and* its descendants (the polling
        # watcher and scan-based pairing do that). The ancestor event is applied
        # first, so the descendant's source is already gone while its destination
        # exists: this event is redundant, not an error.
        if not Path(dst_dir.path).exists():
            raise
        log.debug(
            f"{ActionLabel.RENAME} Skipped already-applied directory rename "
            f'"{src_dir.path}" -> "{dst_dir.path}" (CID: {cid})'
        )
        return None
    log.info(f'{ActionLabel.RENAME} Renamed "{src_dir.path}" -> "{dst_dir.path}" (CID: {cid})')
    # Causal bookkeeping is best-effort: the on-disk rename already happened, so a
    # failure here must not abort the event broadcast (peers would never learn).
    try:
        record_deletion_tree(bucket, bucket_dir, dst_dir.path, cid=cid, moved_from=src_dir.path)
        move_version_prefix(bucket, bucket_dir, src_dir.path, dst_dir.path)
        supersede_deletion_tree(bucket, bucket_dir, dst_dir.path)
    except Exception as e:  # pragma: no cover - best-effort bookkeeping
        log.warning(f"Could not update causal state for {dst_dir.path}: {e}")
    return Event(cid, bucket_dir, bucket, EventName.renamed, src_dir, dst_dir)


def _handle_file_rename(
    src: dict[str, Any], dst: dict[str, Any], bucket_dir: str, bucket: str, cid: str
) -> Event | None:
    """Apply a file rename event; None when it is redundant or rejected."""
    src_file = File.from_dict(src, bucket_dir, False)
    dst_file = File.from_dict(dst, bucket_dir, False)
    if not _validate_path(src_file.filepath, bucket_dir):
        return None
    if not _validate_path(dst_file.filepath, bucket_dir):
        return None
    if not (src_file.filepath and dst_file.filepath):
        return None
    if not links_stay_confined(Path(src_file.filepath), Path(dst_file.filepath), bucket_dir):
        log.warning(
            f"{ActionLabel.SECURITY} Refused rename of link {src_file.filepath!r} -> "
            f"{dst_file.filepath!r}: it would resolve outside the bucket (CID: {cid})"
        )
        return None
    destination = Path(dst_file.filepath)
    if Path(src_file.filepath).exists() and (destination.is_symlink() or destination.exists()):
        # Never an overwrite, as in ``PATCH …/files``: the bytes at the destination
        # may be a version the sender has not seen. Its reconcile settles the pair.
        log.warning(
            f'{ActionLabel.RENAME} Refused "{src_file.filepath}" -> "{dst_file.filepath}": '
            f"the destination exists (CID: {cid})"
        )
        return None
    try:
        rename(src_file.filepath, dst_file.filepath)
    except FileNotFoundError:
        # Same redundancy as the directory branch: a descendant was moved by its
        # renamed ancestor, so its own event has nothing left to do.
        if not Path(dst_file.filepath).exists():
            raise
        log.debug(
            f"{ActionLabel.RENAME} Skipped already-applied rename "
            f'"{src_file.filepath}" -> "{dst_file.filepath}" (CID: {cid})'
        )
        return None
    log.info(
        f'{ActionLabel.RENAME} Renamed "{src_file.filepath}" -> "{dst_file.filepath}" (CID: {cid})'
    )
    # Causal bookkeeping is best-effort (see the directory branch).
    try:
        record_path_deletion(bucket, bucket_dir, src_file.filepath, cid=cid)
        move_version(bucket, bucket_dir, src_file.filepath, dst_file.filepath)
        supersede_deletion(bucket, bucket_dir, dst_file.filepath, advertised=dst_file)
        dst_file.version = server_version_info(bucket, bucket_dir, dst_file.filepath)
    except Exception as e:  # pragma: no cover - best-effort bookkeeping
        log.warning(f"Could not update causal state for {dst_file.filepath}: {e}")
    return Event(cid, bucket_dir, bucket, EventName.renamed, src_file, dst_file)


async def handle_symlink_event(
    src: dict[str, Any] | None,
    bucket_dir: str,
    bucket: str,
    cid: str,
) -> Event | None:
    """
    Handle 'symlink' events - create or update symbolic links.

    Args:
        src: Source object data from the event.
        bucket_dir: Full path to the bucket directory.
        bucket: Bucket name.
        cid: Client ID.

    Returns:
        Event object if successful, None otherwise.
    """
    if not src:
        return None

    if src.get("type") == "symlink":
        link = Symlink.from_dict(src, strip_dir_prefix=False)
        link.filepath = f"{bucket_dir}/{link.filepath.lstrip('/')}"
        target = link.target

        if link.filepath and target:
            if not _validate_path(link.filepath, bucket_dir):
                return None

            if not is_safe_symlink_target(link.filepath, target, bucket_dir):
                log.warning(
                    f"{ActionLabel.SECURITY} Rejected unsafe symlink {link.filepath!r} -> {target!r} "
                    f"(target escapes bucket directory)"
                )
                return None

            async with path_lock(link.filepath):
                result = await asyncio.to_thread(
                    replace_with_symlink,
                    bucket,
                    link.filepath,
                    target,
                    bucket_dir=bucket_dir,
                    cid=cid,
                )
            if result not in (SymlinkResult.CREATED, SymlinkResult.UNCHANGED):
                log.warning(
                    f'{ActionLabel.SYMLINK} Symlink "{link.filepath}" not created: {result.value}'
                )
                return None

            log.info(f'{ActionLabel.SYMLINK} Symlink "{link.filepath}" -> "{target}" (CID: {cid})')
            return Event(cid, bucket_dir, bucket, EventName.symlink, link)

    return None

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Symlink creation endpoint for HSYNC Server.

This module provides the REST API endpoint for creating symbolic links
inside a bucket. The peer sends the symlink structurally (path + target)
and the server creates the link, never dereferencing a file or directory.
"""

import asyncio
from typing import Annotated

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from hsync_common.deletions import covered_by_tree_delete
from hsync_common.path_validation import is_safe_symlink_target
from hsync_common.protocol.rest import REST_SYMLINKS_SUFFIX, rest_bucket_template
from hsync_common.symlink_fs import SymlinkResult
from loguru import logger as log

from hsync_server.api.authz import check_bucket_access, check_session_cid
from hsync_server.api.paths import require_within_bucket, resolve_within_bucket
from hsync_server.auth import AuthContext, verify_api_key
from hsync_server.constants import ActionLabel
from hsync_server.exceptions import ConflictError, InvalidPathError
from hsync_server.file_lock_manager import path_lock
from hsync_server.maintenance import replace_with_symlink
from hsync_server.rate_limiter import RATE_LIMIT_DEFAULT, limiter
from hsync_server.routers import auth_router


@auth_router.post(rest_bucket_template(REST_SYMLINKS_SUFFIX))
@limiter.limit(RATE_LIMIT_DEFAULT)
async def create_symlink(
    request: Request,  # Required by rate limiter
    bucket: str,
    ctx: Annotated[AuthContext, Depends(verify_api_key)],
    path: str,
    target: str,
    cid: str = "",
) -> JSONResponse:
    """Create a symlink inside a bucket.

    The peer sends the symlink structurally (path + target); the server
    creates the link in the filesystem, never dereferencing it. Escaping
    targets are rejected via ``is_safe_symlink_target``.

    Args:
        bucket: Target bucket name.
        path: Bucket-relative path for the symlink to create.
        target: The symlink target (what it points to).
        cid: Optional client ID (for echo suppression on LAN master;
            unused on the central server).

    Returns:
        201 on success, 400 on invalid/unsafe input or non-empty directory
        at the destination.

    Raises:
        InvalidBucketNameError: If bucket name is invalid.
        InvalidPathError: If path is invalid.
        ValidationError: If the client ID is malformed.
        ConflictError: If the client ID is in use by another account.
    """
    check_bucket_access(bucket, ctx)
    if cid:
        check_session_cid(bucket, cid, ctx)
    cid_suffix = f" (CID: {cid})" if cid else ""
    bucket_root = resolve_within_bucket(bucket, "") or ""

    if not path:
        raise InvalidPathError(details={"path": path})

    # Confine to *this* bucket: both path and target are untrusted input.
    # The final component is NOT dereferenced: an existing endpoint symlink
    # must be seen as the link (and replaced as such), never as its target.
    absolute = require_within_bucket(bucket, path, resolve_final=False)

    if not target:
        raise InvalidPathError(details={"path": path, "reason": "target is required"})

    # A link is content: planting one inside a subtree being removed would
    # recreate what the deleting peer deleted (see hsync_common.deletions).
    if covered_by_tree_delete(absolute):
        log.debug(f"[TREE-DELETE] Refused a symlink inside an in-flight delete: {absolute}")
        raise ConflictError(
            message="Path is being deleted",
            details={"bucket": bucket, "filename": path},
        )

    if not is_safe_symlink_target(absolute, target, bucket_root):
        log.warning(
            f"{ActionLabel.SECURITY} Symlink target escapes bucket, "
            f'not creating: "{absolute}" -> "{target}"'
        )
        raise InvalidPathError(details={"path": path, "reason": "target escapes bucket"})

    async with path_lock(absolute):
        result = await asyncio.to_thread(
            replace_with_symlink,
            bucket,
            absolute,
            target,
            bucket_dir=bucket_root,
            cid=cid or None,
        )
    if result is SymlinkResult.CREATED:
        log.info(f'{ActionLabel.SYMLINK} "{absolute}" -> "{target}"{cid_suffix}')
        return JSONResponse(status_code=201, content={"status": "created"})
    if result is SymlinkResult.UNCHANGED:
        return JSONResponse(status_code=200, content={"status": "already exists"})
    if result is SymlinkResult.SKIPPED_UNSUPPORTED:
        return JSONResponse(status_code=200, content={"status": "skipped"})
    if result is SymlinkResult.REFUSED_NON_EMPTY:
        log.warning(
            f"{ActionLabel.SECURITY} Refusing to replace non-empty directory "
            f'with symlink: "{absolute}"{cid_suffix}'
        )
        raise InvalidPathError(
            details={"path": path, "reason": "cannot replace non-empty directory"}
        ) from None
    if result is SymlinkResult.UNSAFE_TARGET:
        raise InvalidPathError(details={"path": path, "reason": "target escapes bucket"})
    raise InvalidPathError(details={"path": path, "reason": "target is required"})

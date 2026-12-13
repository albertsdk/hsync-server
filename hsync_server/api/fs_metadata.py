# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Permission helpers for server-owned paths and remote-supplied modes.

Use these only when the path was resolved by the server itself (a publish
destination, a moved tree, a delta temp). For a path that arrived from the
wire, use the descriptor-relative ``*_within`` helpers in
:mod:`hsync_server.api.paths`, which cannot be retargeted by a swapped parent.
"""

from __future__ import annotations

from asyncio import to_thread

from hsync_common.permissions import apply_remote_permissions
from hsync_common.permissions import get_permissions as _read_permissions
from loguru import logger as log


async def get_permissions(obj_path: str) -> str:
    """
    Get the file permissions as a canonical octal string.

    Use when: the path is server-owned.

    Args:
        obj_path: Path to the file or directory.

    Returns:
        Octal permission string (e.g., '644').
    """
    return await to_thread(_read_permissions, obj_path)


async def set_permissions(file_path: str, permissions: str) -> None:
    """
    Set file permissions from a canonical octal string.

    Parses an octal permission string (e.g., '664') and applies the
    corresponding numeric mode to the file. The value comes from a remote
    peer, so special bits (setuid/setgid/sticky) are always stripped: a
    synced file must never become a setuid executable on this host.

    Use when: the path is server-owned. For a client-supplied path use
    :func:`hsync_server.api.paths.chmod_within`, which cannot be retargeted by
    a swapped parent.

    Args:
        file_path: Path to the file.
        permissions: Octal permission string (e.g., '644').
    """
    log.debug(f'Set permissions: "{file_path}" ({permissions})')
    await to_thread(apply_remote_permissions, file_path, permissions)


async def set_directory_permissions(dir_path: str, permissions: str) -> None:
    """Set directory permissions without making bucket storage inaccessible.

    Directory permissions come from clients as an octal string (for example
    ``755``).  The server must always keep owner rwx access on bucket
    directories so that it can traverse, update and back up its own storage
    tree. Special bits (setuid/setgid/sticky) are stripped first, as the
    value is supplied by a remote peer.

    Use when: the directory is server-owned (a move destination, a restored
    tree). A client-named file uses the ``*_within`` family.
    """
    log.debug(f'Set directory permissions: "{dir_path}" ({permissions})')
    await to_thread(apply_remote_permissions, dir_path, permissions, directory=True)

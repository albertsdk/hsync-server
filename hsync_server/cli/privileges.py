# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Run the ``admin`` commands as the owner of the server's data.

A packaged install runs the daemon as a dedicated user (``_hsync-server``) but
the admin CLI as root, because only root can read the conffile. Every file the
CLI creates (a rotated TLS key, a new state DB, the built-in admin token) would
then belong to root, and the daemon could no longer read it. Once the conffile
has been loaded, the CLI therefore switches to the user and group that own the
data directories, like ``sudo -u postgres`` for PostgreSQL's tools.
"""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import ValidationError

from hsync_server.config import get_buckets_path, get_state_dir


def _data_owner() -> tuple[int, int] | None:
    """Return ``(uid, gid)`` of the first existing data directory, if any."""
    try:
        candidates = [Path(get_state_dir()), Path(get_buckets_path())]
    except ValidationError:
        # The command itself reports the invalid configuration.
        return None
    candidates.append(candidates[0].parent)
    for directory in candidates:
        try:
            st = directory.stat()
        except OSError:
            continue
        return st.st_uid, st.st_gid
    return None


def drop_root_privileges() -> None:
    """Switch a root process to the owner of the data directories.

    No-op off POSIX, when not running as root, or when the data belongs to root
    (a root-run installation keeps running as root).
    """
    if os.name != "posix" or os.geteuid() != 0:
        return
    owner = _data_owner()
    if owner is None or owner[0] == 0:
        return
    uid, gid = owner
    import pwd  # POSIX-only module

    try:
        os.initgroups(pwd.getpwuid(uid).pw_name, gid)
    except KeyError:
        os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)

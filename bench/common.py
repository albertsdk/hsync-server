# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Helpers shared by the hsync-server L1 micro-benchmarks (stdlib only).

The measurement core is :mod:`measurement`, a mirror of the canonical copy in
``hsync-common/bench``; the ``bench_*.py`` scripts import it through this module.
It never imports ``hsync_server``: the harness must stay usable even if the
server internals are rewritten.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from measurement import (
    ALPHABET,
    BenchResult,
    add_json_out,
    make_cid,
    make_cids,
    maybe_write_json,
    measure,
    measure_async,
    percentile,
    print_table,
    scaled_warmup,
)

__all__ = [
    "ALPHABET",
    "BenchResult",
    "add_json_out",
    "isolate_server_state",
    "make_cid",
    "make_cids",
    "make_hex",
    "maybe_write_json",
    "measure",
    "measure_async",
    "percentile",
    "print_table",
    "scaled_warmup",
]


def make_hex(n: int, length: int = 64) -> str:
    """Deterministic lowercase-hex string of ``length`` chars for counter ``n``."""
    hex_chars = "0123456789abcdef"
    chars: list[str] = []
    value = n
    for _ in range(length):
        chars.append(hex_chars[value % 16])
        value //= 16
    return "".join(reversed(chars))


def isolate_server_state(prefix: str = "hsync_bench_") -> None:
    """Redirect ``HSYNC_STATE_DIR``/``HSYNC_BUCKETS`` to a fresh temp directory.

    The server ``get_settings()`` is a cached singleton, so the env must be set
    **before** importing any ``hsync_server`` module that resolves paths at
    runtime (the ``versions``/``tombstones``/``auth`` stores open ``state DB``
    under ``state_dir``). The temp directory intentionally lives for the whole
    short-lived bench subprocess (the OS reclaims it) and never touches the
    repository's real ``state/``/``buckets/``.
    """
    root = Path(tempfile.mkdtemp(prefix=prefix))
    for name in ("state", "buckets"):
        (root / name).mkdir()
    os.environ["HSYNC_STATE_DIR"] = str(root / "state")
    os.environ["HSYNC_BUCKETS"] = str(root / "buckets")

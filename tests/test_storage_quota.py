# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Unit tests for the per-account storage quota bucket walk."""

from __future__ import annotations

import os
from pathlib import Path

from hsync_server.storage_quota import _walk_size


class TestWalkSize:
    def test_reserved_staging_names_are_skipped(self, tmp_path: Path):
        (tmp_path / "kept.bin").write_bytes(b"k" * 10)
        (tmp_path / "f.bin.part").write_bytes(b"p" * 100)
        (tmp_path / ".hsync-upload-abc.part").write_bytes(b"u" * 100)
        (tmp_path / "f.bin.delta.part").write_bytes(b"d" * 100)

        assert _walk_size(tmp_path) == 10

    def test_names_a_client_can_upload_are_always_counted(self, tmp_path: Path):
        # Staging-looking names that do not end in the reserved suffix are
        # ordinary files: skipping them would let a tenant bypass the quota.
        (tmp_path / "movie.delta.part.mkv").write_bytes(b"m" * 7)
        (tmp_path / ".hsync-upload-x").write_bytes(b"x" * 5)

        assert _walk_size(tmp_path) == 12

    def test_a_hard_linked_inode_is_counted_once(self, tmp_path: Path):
        (tmp_path / "f.bin").write_bytes(b"f" * 9)
        os.link(tmp_path / "f.bin", tmp_path / "f.bin.backup.part.part")

        assert _walk_size(tmp_path) == 9

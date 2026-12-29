"""Tests for the overwrite snapshot helpers (hard link with copy fallback)."""

import os
from pathlib import Path

from hsync_common.constants import PARTIAL_DELTA_SUFFIX, PARTIAL_DOWNLOAD_SUFFIX
from hsync_common.path_validation import MAX_PATH_COMPONENT_BYTES, is_internal_name
from hsync_common.transfer_paths import transfer_sidecar

from hsync_server.api.files import upload as upload_mod
from hsync_server.api.files.upload import _link_or_copy, _restore_backup_on_failure
from hsync_server.constants import BACKUP_SUFFIX


class TestLinkOrCopy:
    def test_prefers_hard_link(self, tmp_path):
        src = tmp_path / "orig.bin"
        src.write_bytes(b"previous content")
        backup = tmp_path / f"orig.bin{BACKUP_SUFFIX}"

        _link_or_copy(str(src), str(backup))

        assert backup.read_bytes() == b"previous content"
        assert backup.stat().st_ino == src.stat().st_ino

        # Publishing a new inode (the upload path's atomic replace) must leave
        # the snapshot untouched.
        new = tmp_path / "new.bin"
        new.write_bytes(b"new content")
        os.replace(new, src)
        assert backup.read_bytes() == b"previous content"
        assert src.read_bytes() == b"new content"

    def test_falls_back_to_copy_when_link_unsupported(self, tmp_path, monkeypatch):
        src = tmp_path / "orig.bin"
        src.write_bytes(b"previous content")
        backup = tmp_path / f"orig.bin{BACKUP_SUFFIX}"

        def _no_link(*args, **kwargs):
            raise OSError("links unsupported")

        monkeypatch.setattr(upload_mod, "link", _no_link)
        _link_or_copy(str(src), str(backup))

        assert backup.read_bytes() == b"previous content"
        assert backup.stat().st_ino != src.stat().st_ino

    def test_stale_backup_is_replaced(self, tmp_path):
        src = tmp_path / "orig.bin"
        src.write_bytes(b"previous content")
        backup = tmp_path / f"orig.bin{BACKUP_SUFFIX}"
        backup.write_bytes(b"stale")

        # A pre-existing destination makes link fail with FileExistsError.
        _link_or_copy(str(src), str(backup))

        assert backup.read_bytes() == b"previous content"


class TestRestoreBackupOnFailure:
    def test_linked_snapshot_of_an_unchanged_target_is_removed(self, tmp_path):
        """A rename between two links to one inode is a no-op: unlink instead."""
        target = tmp_path / "f.txt"
        target.write_bytes(b"previous")
        backup = tmp_path / f"f.txt{BACKUP_SUFFIX}"
        _link_or_copy(str(target), str(backup))

        _restore_backup_on_failure(str(backup), str(target))

        assert not backup.exists()
        assert target.read_bytes() == b"previous"

    def test_copied_snapshot_replaces_a_changed_target(self, tmp_path):
        target = tmp_path / "f.txt"
        backup = tmp_path / f"f.txt{BACKUP_SUFFIX}"
        backup.write_bytes(b"previous")
        target.write_bytes(b"half-written")

        _restore_backup_on_failure(str(backup), str(target))

        assert not backup.exists()
        assert target.read_bytes() == b"previous"


def test_transfer_sidecars_switch_at_each_suffix_limit(tmp_path):
    for suffix in (PARTIAL_DOWNLOAD_SUFFIX, PARTIAL_DELTA_SUFFIX, BACKUP_SUFFIX):
        last_short = "a" * (MAX_PATH_COMPONENT_BYTES - len(suffix))
        assert transfer_sidecar(tmp_path / last_short, suffix) == str(
            tmp_path / (last_short + suffix)
        )
        first_long = tmp_path / (last_short + "a")
        compact = Path(transfer_sidecar(first_long, suffix))
        assert compact.parent == tmp_path
        assert len(compact.name.encode()) <= MAX_PATH_COMPONENT_BYTES
        assert is_internal_name(compact.name)
        assert is_internal_name(compact.stem)
        assert compact != Path(transfer_sidecar(tmp_path / (last_short + "b"), suffix))
    target = tmp_path / ("a" * MAX_PATH_COMPONENT_BYTES)
    assert (
        len(
            {
                transfer_sidecar(target, suffix)
                for suffix in (PARTIAL_DOWNLOAD_SUFFIX, PARTIAL_DELTA_SUFFIX, BACKUP_SUFFIX)
            }
        )
        == 3
    )

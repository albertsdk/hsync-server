"""
Tests for file utility functions.
"""

from datetime import UTC

from hsync_server.api import file_utils


class TestIsSentinelFile:
    """Tests for is_sentinel_file function."""

    def test_is_sentinel_file(self):
        """Test sentinel file detection."""
        from hsync_server.constants import HSYNCKEEP_FILENAME

        assert file_utils.is_sentinel_file(f"/path/to/{HSYNCKEEP_FILENAME}") is True
        assert file_utils.is_sentinel_file("/path/to/other.txt") is False


class TestEnsureSentinelInDir:
    """Tests for ensure_sentinel_in_dir function."""

    def test_creates_sentinel_in_empty_dir(self, tmp_path):
        """Sentinel is created in empty directory."""
        from hsync_server.constants import HSYNCKEEP_FILENAME

        file_utils.ensure_sentinel_in_dir(str(tmp_path))
        sentinel_path = tmp_path / HSYNCKEEP_FILENAME
        assert sentinel_path.exists()

    def test_does_not_create_sentinel_in_non_empty_dir(self, tmp_path):
        """Sentinel is not created if directory has files."""
        from hsync_server.constants import HSYNCKEEP_FILENAME

        (tmp_path / "file.txt").write_text("content")

        file_utils.ensure_sentinel_in_dir(str(tmp_path))
        sentinel_path = tmp_path / HSYNCKEEP_FILENAME
        assert not sentinel_path.exists()

    def test_does_not_create_duplicate_sentinel(self, tmp_path):
        """An existing sentinel is left as the only entry in the directory."""
        from hsync_server.constants import HSYNCKEEP_FILENAME

        sentinel_path = tmp_path / HSYNCKEEP_FILENAME
        sentinel_path.write_text("keep")

        assert file_utils.ensure_sentinel_in_dir(str(tmp_path)) is None
        assert list(tmp_path.iterdir()) == [sentinel_path]
        assert sentinel_path.read_text() == "keep"

    def test_handles_nonexistent_dir(self, tmp_path):
        """A nonexistent directory is neither created nor populated."""
        nonexistent = tmp_path / "nonexistent"

        assert file_utils.ensure_sentinel_in_dir(str(nonexistent)) is None
        assert not nonexistent.exists()

    def test_handles_file_instead_of_dir(self, tmp_path):
        """A path that is a regular file is left untouched."""
        file_path = tmp_path / "file.txt"
        file_path.write_text("content")

        assert file_utils.ensure_sentinel_in_dir(str(file_path)) is None
        assert file_path.read_text() == "content"
        assert [p.name for p in tmp_path.iterdir()] == ["file.txt"]


class TestCleanupEmptyDir:
    """Tests for cleanup_empty_dir function."""

    def test_removes_empty_dir(self, tmp_path):
        """Empty directory is removed."""
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()

        file_utils.cleanup_empty_dir(str(empty_dir))
        assert not empty_dir.exists()

    def test_keeps_non_empty_dir(self, tmp_path):
        """Non-empty directory is kept."""
        (tmp_path / "file.txt").write_text("content")

        file_utils.cleanup_empty_dir(str(tmp_path))
        assert tmp_path.exists()

    def test_keeps_dir_with_hidden_file(self, tmp_path):
        """Directory with hidden file is kept."""
        (tmp_path / ".hidden").write_text("content")

        file_utils.cleanup_empty_dir(str(tmp_path))
        assert tmp_path.exists()

    def test_handles_nonexistent_dir(self, tmp_path):
        """A nonexistent directory is a no-op and stays absent."""
        nonexistent = tmp_path / "nonexistent"

        assert file_utils.cleanup_empty_dir(str(nonexistent)) is None
        assert not nonexistent.exists()

    def test_handles_file_instead_of_dir(self, tmp_path):
        """A regular file is never deleted by the directory cleanup."""
        file_path = tmp_path / "file.txt"
        file_path.write_text("content")

        assert file_utils.cleanup_empty_dir(str(file_path)) is None
        assert file_path.is_file()
        assert file_path.read_text() == "content"

    def test_does_not_remove_bucket_root(self, tmp_path):
        """Bucket root is preserved even when empty.

        Regression test: a malicious or legacy client could delete the
        ``.hsynckeep`` sentinel at the bucket root and trigger cleanup
        of the parent directory, which is the bucket itself. The guard
        must prevent that from wiping the whole bucket.
        """
        bucket = tmp_path / "bucket"
        bucket.mkdir()

        file_utils.cleanup_empty_dir(str(bucket), bucket_root=str(bucket))
        assert bucket.exists(), "Bucket root must not be removed"

    def test_does_not_remove_bucket_root_with_trailing_slash(self, tmp_path):
        """Trailing slashes and symlink-resolved paths still match the root guard."""
        bucket = tmp_path / "bucket"
        bucket.mkdir()

        file_utils.cleanup_empty_dir(str(bucket) + "/", bucket_root=str(bucket))
        assert bucket.exists()

    def test_still_removes_empty_subdir_with_bucket_root_arg(self, tmp_path):
        """Sub-directories within the bucket are still cleaned up."""
        bucket = tmp_path / "bucket"
        sub = bucket / "sub"
        sub.mkdir(parents=True)

        file_utils.cleanup_empty_dir(str(sub), bucket_root=str(bucket))
        assert not sub.exists()
        assert bucket.exists()


class TestUpdateFileTimestamp:
    """Tests for update_file_timestamp function."""

    def test_update_mtime_unix_timestamp(self, tmp_path):
        """Update mtime with Unix timestamp."""
        test_file = tmp_path / "test.txt"
        test_file.write_text("content")

        file_utils.update_file_timestamp(str(test_file), mtime="1609459200")

        stat = test_file.stat()
        assert abs(stat.st_mtime - 1609459200) < 1

    def test_update_mtime_iso_format(self, tmp_path):
        """Update mtime with ISO format timestamp (treated as UTC)."""
        from datetime import datetime

        test_file = tmp_path / "test.txt"
        test_file.write_text("content")

        file_utils.update_file_timestamp(str(test_file), mtime="2021-01-01T00:00:00")

        stat = test_file.stat()
        # Naive ISO timestamps are treated as UTC (consistent with
        # hsync_common.time_utils.to_epoch and industry best practice).
        expected = datetime.fromisoformat("2021-01-01T00:00:00").replace(tzinfo=UTC).timestamp()
        assert abs(stat.st_mtime - expected) < 1

    def test_atime_mirrors_mtime(self, tmp_path):
        """atime is set to mtime; the wire ctime is never applied."""
        test_file = tmp_path / "test.txt"
        test_file.write_text("content")

        file_utils.update_file_timestamp(str(test_file), mtime="1609545600")

        stat = test_file.stat()
        assert abs(stat.st_mtime - 1609545600) < 1
        # atime must follow mtime
        assert abs(stat.st_atime - 1609545600) < 1

    def test_no_timestamp_provided(self, tmp_path):
        """No timestamp update if neither provided."""
        test_file = tmp_path / "test.txt"
        test_file.write_text("content")
        original_mtime = test_file.stat().st_mtime

        file_utils.update_file_timestamp(str(test_file))

        # Should not change (utime not called)
        assert test_file.stat().st_mtime == original_mtime

    def test_whitespace_only_mtime_is_ignored(self, tmp_path):
        """A blank mtime parses to no epoch: the file is left untouched."""
        test_file = tmp_path / "test.txt"
        test_file.write_text("content")
        original_mtime = test_file.stat().st_mtime

        assert file_utils.update_file_timestamp(str(test_file), mtime="   ") is None

        assert test_file.stat().st_mtime == original_mtime
        assert test_file.read_text() == "content"

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Bucket inventory (FS ∪ membership) and deletion mixin."""

from __future__ import annotations

from pathlib import Path

from hsync_common.models.sqlstore import sqlite_transaction

from .db import AuthStoreBase

__all__ = ["BucketsMixin"]


def _iter_bucket_dirs(buckets_root: Path):
    """Yield bucket directory entries, skipping hidden names and non-directories."""
    for entry in buckets_root.iterdir():
        if entry.name.startswith("."):
            continue
        if entry.is_dir():
            yield entry


class BucketsMixin(AuthStoreBase):
    """Bucket listing/deletion operations (see ``DbMixin`` for the connection)."""

    # ------------------------------------------------------------------
    # Bucket inventory (FS ∪ membership)
    # ------------------------------------------------------------------

    def list_all_buckets(self) -> list[dict]:
        """Return a list of bucket dicts: ``{name, on_disk, owner, members}``.

        Merges filesystem directories with ``bucket_members`` rows.  Hidden
        directories (starting with ``.``) are excluded.
        """
        from hsync_server.config import get_buckets_path

        buckets_root = Path(get_buckets_path())
        fs_dirs: set[str] = set()
        if buckets_root.exists():
            for entry in _iter_bucket_dirs(buckets_root):
                fs_dirs.add(entry.name)

        with self._lock:
            member_rows = self.conn.execute(
                """
                SELECT m.bucket, m.client_id, m.role, c.name as client_name
                FROM bucket_members m
                LEFT JOIN clients c ON c.id = m.client_id
                ORDER BY m.bucket, m.role
                """
            ).fetchall()

        bucket_map: dict[str, dict] = {}
        for r in member_rows:
            b = r["bucket"]
            if b not in bucket_map:
                bucket_map[b] = {"name": b, "on_disk": b in fs_dirs, "owner": None, "members": []}
            member_entry: dict[str, str] = {
                "id": r["client_id"],
                "name": r["client_name"] or "?",
                "role": r["role"],
            }
            if r["role"] == "owner":
                bucket_map[b]["owner"] = member_entry
            else:
                bucket_map[b]["members"].append(member_entry)

        # Add FS-only orphans.
        for name in sorted(fs_dirs):
            if name not in bucket_map:
                bucket_map[name] = {"name": name, "on_disk": True, "owner": None, "members": []}

        return sorted(bucket_map.values(), key=lambda b: b["name"])

    # ------------------------------------------------------------------
    # Bucket deletion (admin only)
    # ------------------------------------------------------------------

    def _delete_bucket_db(self, bucket: str) -> None:
        """Delete *bucket*'s membership rows (caller holds the transaction).

        Its sync state lives in the per-bucket state DB, not here: see
        :meth:`_purge_bucket_state`.
        """
        self.conn.execute("DELETE FROM bucket_members WHERE bucket = ?", (bucket,))

    @staticmethod
    def _purge_bucket_state(bucket: str) -> None:
        """Drop *bucket*'s versions, tombstones, rename journal and preserved history."""
        from hsync_server import history
        from hsync_server.bucket_state import purge_bucket_state

        purge_bucket_state(bucket)
        history.purge_bucket(bucket)

    @staticmethod
    def _delete_bucket_fs(bucket: str) -> None:
        """Remove the bucket directory from disk."""
        from shutil import rmtree

        from hsync_server.config import get_buckets_path

        bucket_dir = Path(get_buckets_path()) / bucket
        if bucket_dir.exists():
            rmtree(bucket_dir)

    def delete_bucket(self, bucket: str) -> bool:
        """Delete everything the server keeps for *bucket* (admin only, checked by caller).

        Membership rows, sync state, preserved history and the directory go
        together, so a bucket missing on disk (a "ghost") is deleted like any
        other. Returns ``False`` when the server knows nothing of *bucket*: no
        membership row and no directory.
        """
        from hsync_server.config import get_buckets_path

        on_disk = (Path(get_buckets_path()) / bucket).is_dir()
        with self._lock, sqlite_transaction(self.conn):
            known = self.conn.execute(
                "SELECT 1 FROM bucket_members WHERE bucket = ? LIMIT 1", (bucket,)
            ).fetchone()
            self._delete_bucket_db(bucket)
        if known is None and not on_disk:
            return False
        self._purge_bucket_state(bucket)
        self._delete_bucket_fs(bucket)
        return True

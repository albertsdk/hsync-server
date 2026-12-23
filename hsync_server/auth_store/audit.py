# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Administrative audit trail (``AuditMixin``).

One row per administrative request through the REST API, whatever its outcome
(see ``hsync_server.audit``). Rows name the actor by id *and* name and carry no
foreign key, so the trail outlives a deleted account. The table is bounded to
the most recent :data:`AUDIT_MAX_ROWS` rows.
"""

from __future__ import annotations

from dataclasses import dataclass

from hsync_common.models.sqlstore import sqlite_transaction

from .db import AuthStoreBase

__all__ = ["AUDIT_MAX_ROWS", "AuditMixin", "AuditRecord"]

# Months of console use at a busy installation, a few MB in SQLite.
AUDIT_MAX_ROWS = 10_000


@dataclass(frozen=True)
class AuditRecord:
    """One administrative request. ``id`` is ``None`` until it is stored."""

    at: int
    actor_id: str | None
    actor_name: str | None
    via: str | None
    method: str
    path: str
    status: int
    address: str
    detail: str | None = None
    id: int | None = None


class AuditMixin(AuthStoreBase):
    """Append and page through the audit trail."""

    def record_audit(self, record: AuditRecord) -> None:
        """Append *record* and drop rows past :data:`AUDIT_MAX_ROWS`."""
        with self._lock, sqlite_transaction(self.conn):
            cursor = self.conn.execute(
                """
                INSERT INTO admin_audit
                  (at, actor_id, actor_name, via, method, path, detail, status, address)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.at,
                    record.actor_id,
                    record.actor_name,
                    record.via,
                    record.method,
                    record.path,
                    record.detail,
                    record.status,
                    record.address,
                ),
            )
            self.conn.execute(
                "DELETE FROM admin_audit WHERE id <= ?",
                ((cursor.lastrowid or 0) - AUDIT_MAX_ROWS,),
            )

    def list_audit(self, *, limit: int, before_id: int | None = None) -> list[AuditRecord]:
        """Up to *limit* records, newest first, older than *before_id* when given."""
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT id, at, actor_id, actor_name, via, method, path, detail, status, address
                FROM admin_audit
                WHERE ? IS NULL OR id < ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (before_id, before_id, limit),
            ).fetchall()
        return [
            AuditRecord(
                id=row["id"],
                at=row["at"],
                actor_id=row["actor_id"],
                actor_name=row["actor_name"],
                via=row["via"],
                method=row["method"],
                path=row["path"],
                detail=row["detail"],
                status=row["status"],
                address=row["address"],
            )
            for row in rows
        ]

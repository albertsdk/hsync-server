# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Admin REST API: server overview, effective configuration, live connections and
storage maintenance (ADR-0067).

These are the views and actions the web console needs beyond account and bucket
management. Maintenance runs the same functions as ``hsync-server admin
maintenance`` and ``admin history prune``, and defaults to a dry run: a request
deletes only when it says ``"dry_run": false``. No answer exposes an absolute
server path.

Consumers: ``hsync_server.main`` (imported before ``admin_router`` is included).
"""

from __future__ import annotations

import time
from asyncio import to_thread
from pathlib import Path
from typing import Any

from fastapi import Query, Request, status
from fastapi.responses import Response
from hsync_common.disk import disk_usage
from hsync_common.protocol.rest import (
    REST_ADMIN_ACTIVITY_PATH,
    REST_ADMIN_AUDIT_PATH,
    REST_ADMIN_CONFIG_PATH,
    REST_ADMIN_CONNECTION_PATH,
    REST_ADMIN_CONNECTIONS_PATH,
    REST_ADMIN_HISTORY_PRUNE_PATH,
    REST_ADMIN_OVERVIEW_PATH,
    REST_ADMIN_PRUNE_BACKUPS_PATH,
    REST_ADMIN_PRUNE_CONFLICTS_PATH,
)
from loguru import logger as log
from pydantic import BaseModel, Field, SecretStr

from hsync_server import history, server_info
from hsync_server.activity import SAMPLE_INTERVAL_S, activity
from hsync_server.api.admin import StoreDep, admin_router
from hsync_server.api.authz import bucket_path
from hsync_server.api.connection_manager import bucket_manager
from hsync_server.api.responses import not_found_response
from hsync_server.config import Settings, get_buckets_path, get_settings, get_ssl_enabled
from hsync_server.constants import HSYNC_VERSION
from hsync_server.history_maintenance import bounds_with, prune_now
from hsync_server.maintenance import prune_conflicted_copies, prune_orphaned_backups
from hsync_server.rate_limiter import RATE_LIMIT_ADMIN, limiter

_REDACTED = "<redacted>"


# =============================================================================
# Models
# =============================================================================


class TlsInfo(BaseModel):
    enabled: bool
    fingerprint: str | None = Field(None, description="SHA-256 pin of the served certificate")
    not_valid_after: int | None = Field(None, description="Certificate expiry (Unix UTC)")


class DiskInfo(BaseModel):
    total_bytes: int
    free_bytes: int
    reserve_bytes: int = Field(..., description="HSYNC_MIN_FREE_DISK_SPACE (0 = no reserve)")


class ActivitySampleInfo(BaseModel):
    at: int = Field(..., description="End of the interval (Unix UTC)")
    connections: int = Field(..., description="Live WebSocket sessions at that moment")
    requests: int = Field(..., description="Sync API requests answered in the interval")
    errors: int = Field(..., description="Of those, answered with a 5xx")
    free_bytes: int | None = Field(None, description="Free space on the buckets volume")


class Activity(BaseModel):
    interval_seconds: int
    samples: list[ActivitySampleInfo] = Field(..., description="Oldest first; the last hour")


class AccountCounts(BaseModel):
    total: int
    active: int
    admins: int


class Overview(BaseModel):
    version: str
    started_at: int | None = Field(None, description="Process start (Unix UTC)")
    uptime_seconds: int | None
    tls: TlsInfo
    disk: DiskInfo | None = Field(
        None, description="Volume holding the buckets; null if unreadable"
    )
    accounts: AccountCounts
    buckets: int
    connections: int
    history_bytes: int


class ConfigEntry(BaseModel):
    name: str = Field(..., description="Environment variable")
    value: Any
    default: Any
    overridden: bool = Field(..., description="Set by the environment or an env-file")
    description: str | None


class ConnectionInfo(BaseModel):
    cid: str
    bucket: str
    account_id: str
    account_name: str
    address: str
    connected_at: int


class AuditEntry(BaseModel):
    id: int
    at: int
    actor_id: str | None
    actor_name: str | None
    via: str | None = Field(None, description="'token' or 'session'; null when unauthenticated")
    method: str
    path: str
    status: int
    address: str


class AuditPage(BaseModel):
    entries: list[AuditEntry]
    next_before: int | None = Field(None, description="Pass as 'before' for the next page")


class PruneRequest(BaseModel):
    older_than_days: float = Field(..., ge=0, description="Minimum age of a target, in days")
    bucket: str | None = Field(None, description="One bucket (default: every bucket)")
    dry_run: bool = Field(True, description="Report the targets without deleting them")


class PrunedPath(BaseModel):
    bucket: str
    path: str


class PruneResult(BaseModel):
    dry_run: bool
    count: int
    paths: list[PrunedPath]


class HistoryPruneRequest(BaseModel):
    bucket: str | None = Field(None, description="One bucket (default: every bucket)")
    older_than_days: int | None = Field(None, ge=0, description="Default: the retention policy")
    max_bytes: int | None = Field(
        None, ge=0, description="Byte budget (0 = age bound only; default: the quota policy)"
    )
    dry_run: bool = Field(True, description="Report the targets without deleting them")


class HistoryPruneResult(BaseModel):
    dry_run: bool
    removed: int
    freed_bytes: int
    storage_bytes: int


# =============================================================================
# Overview and configuration
# =============================================================================


def _disk_info() -> DiskInfo | None:
    try:
        usage = disk_usage(get_buckets_path())
    except OSError:
        return None
    return DiskInfo(
        total_bytes=usage.total,
        free_bytes=usage.free,
        reserve_bytes=get_settings().min_free_disk_space,
    )


@admin_router.get(REST_ADMIN_OVERVIEW_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def get_overview(request: Request, response: Response, store: StoreDep) -> Overview:
    """Server health at a glance: version, uptime, TLS, disk, counts."""
    accounts = store.list_accounts()
    buckets = await to_thread(store.list_all_buckets)
    started = server_info.started_at()
    certificate = server_info.served_certificate()
    return Overview(
        version=HSYNC_VERSION,
        started_at=None if started is None else int(started),
        uptime_seconds=None if started is None else int(time.time() - started),
        tls=TlsInfo(
            enabled=get_ssl_enabled(),
            fingerprint=certificate.fingerprint if certificate else None,
            not_valid_after=certificate.not_valid_after if certificate else None,
        ),
        disk=await to_thread(_disk_info),
        accounts=AccountCounts(
            total=len(accounts),
            active=sum(1 for a in accounts if a.status == "active"),
            admins=sum(1 for a in accounts if a.role == "admin"),
        ),
        buckets=len(buckets),
        connections=len(bucket_manager.connections()),
        history_bytes=await to_thread(history.storage_bytes),
    )


def config_entries(settings: Settings) -> list[ConfigEntry]:
    """The effective settings as the operator names them, secrets redacted."""
    prefix = settings.model_config.get("env_prefix", "")
    entries = []
    for name, field in type(settings).model_fields.items():
        value = getattr(settings, name)
        if isinstance(value, SecretStr):
            value = _REDACTED if value.get_secret_value() else None
        default = field.get_default(call_default_factory=True)
        if isinstance(default, SecretStr):
            default = _REDACTED if default.get_secret_value() else None
        entries.append(
            ConfigEntry(
                name=f"{prefix}{name}".upper(),
                value=value,
                default=default,
                overridden=name in settings.model_fields_set,
                description=field.description,
            )
        )
    return entries


@admin_router.get(REST_ADMIN_CONFIG_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def get_config(request: Request, response: Response) -> list[ConfigEntry]:
    """The effective configuration, read-only; secrets are never returned."""
    return config_entries(get_settings())


@admin_router.get(REST_ADMIN_AUDIT_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def list_audit(
    request: Request,
    response: Response,
    store: StoreDep,
    limit: int = Query(100, ge=1, le=500),
    before: int | None = Query(None, ge=1, description="Only entries older than this id"),
) -> AuditPage:
    """The administrative audit trail, newest first."""
    records = await to_thread(store.list_audit, limit=limit, before_id=before)
    entries = [AuditEntry.model_validate(record, from_attributes=True) for record in records]
    return AuditPage(
        entries=entries,
        next_before=entries[-1].id if len(entries) == limit else None,
    )


@admin_router.get(REST_ADMIN_ACTIVITY_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def get_activity(request: Request, response: Response) -> Activity:
    """The last hour of activity samples, for the console's charts."""
    return Activity(
        interval_seconds=SAMPLE_INTERVAL_S,
        samples=[
            ActivitySampleInfo.model_validate(sample, from_attributes=True)
            for sample in activity.samples()
        ],
    )


# =============================================================================
# Live connections
# =============================================================================


@admin_router.get(REST_ADMIN_CONNECTIONS_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def list_connections(request: Request, response: Response) -> list[ConnectionInfo]:
    """Every live WebSocket session, oldest first."""
    rows = [
        ConnectionInfo(
            cid=cid,
            bucket=entry.bucket,
            account_id=entry.account_id,
            account_name=entry.ctx.name,
            address=entry.address,
            connected_at=int(entry.connected_at),
        )
        for cid, entry in bucket_manager.connections()
    ]
    return sorted(rows, key=lambda row: row.connected_at)


@admin_router.delete(REST_ADMIN_CONNECTION_PATH, status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(RATE_LIMIT_ADMIN)
async def close_connection(request: Request, bucket: str, cid: str) -> Response:
    """Close one session; the client reconnects (disable the account to keep it out)."""
    if not bucket_manager.close_connection(bucket, cid):
        return not_found_response("Connection not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# =============================================================================
# Maintenance
# =============================================================================


def _prune_root(bucket: str | None) -> Path | None:
    """The buckets root to prune, or ``None`` when the named bucket is missing.

    A malformed name raises the uniform 400 of ``bucket_path``.
    """
    if bucket is not None:
        return Path(get_buckets_path()) if bucket_path(bucket).is_dir() else None
    root = Path(get_buckets_path())
    return root if root.is_dir() else None


def _relative(root: Path, path: Path) -> PrunedPath:
    bucket, _, relpath = path.relative_to(root).as_posix().partition("/")
    return PrunedPath(bucket=bucket, path=relpath)


async def _run_prune(prune_fn: Any, req: PruneRequest, noun: str) -> Response | PruneResult:
    root = _prune_root(req.bucket)
    if root is None:
        return not_found_response("Bucket not found.")
    removed: list[Path] = await to_thread(
        prune_fn,
        buckets_root=root,
        bucket=req.bucket,
        older_than_s=req.older_than_days * 86400.0,
        dry_run=req.dry_run,
    )
    if not req.dry_run:
        log.info(f"Admin pruned {len(removed)} {noun}")
    return PruneResult(
        dry_run=req.dry_run,
        count=len(removed),
        paths=[_relative(root, path) for path in removed],
    )


@admin_router.post(REST_ADMIN_PRUNE_CONFLICTS_PATH, response_model=PruneResult)
@limiter.limit(RATE_LIMIT_ADMIN)
async def prune_conflicts(
    request: Request, response: Response, req: PruneRequest
) -> Response | PruneResult:
    """Delete conflicted copies older than the given age (``admin maintenance prune-conflicts``)."""
    return await _run_prune(prune_conflicted_copies, req, "conflicted copies")


@admin_router.post(REST_ADMIN_PRUNE_BACKUPS_PATH, response_model=PruneResult)
@limiter.limit(RATE_LIMIT_ADMIN)
async def prune_backups(
    request: Request, response: Response, req: PruneRequest
) -> Response | PruneResult:
    """Delete leftover overwrite snapshots (``admin maintenance prune-backups``)."""
    return await _run_prune(prune_orphaned_backups, req, "overwrite snapshots")


@admin_router.post(REST_ADMIN_HISTORY_PRUNE_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def prune_history(
    request: Request, response: Response, req: HistoryPruneRequest
) -> HistoryPruneResult:
    """Delete preserved versions past the retention bounds (``admin history prune``)."""
    if req.bucket is not None:
        bucket_path(req.bucket)
    bounds = bounds_with(req.older_than_days, req.max_bytes)
    report = await to_thread(prune_now, bounds, bucket=req.bucket, dry_run=req.dry_run)
    if not req.dry_run:
        log.info(f"Admin pruned {report.removed} preserved version(s), {report.freed} B")
    return HistoryPruneResult(
        dry_run=req.dry_run,
        removed=report.removed,
        freed_bytes=report.freed,
        storage_bytes=await to_thread(history.storage_bytes, req.bucket),
    )

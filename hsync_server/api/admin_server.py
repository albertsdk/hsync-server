# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Admin REST API: server overview, configuration, live connections and storage
maintenance (ADR-0067), and the release check (ADR-0068).

These are the views and actions the web console needs beyond account and bucket
management. Maintenance runs the same functions as ``hsync-server admin
maintenance`` and ``admin history prune``, and defaults to a dry run: a request
deletes only when it says ``"dry_run": false``. No answer exposes an absolute
server path.

Consumers: ``hsync_server.main`` (imported before ``admin_router`` is included).
"""

from __future__ import annotations

import threading
import time
import typing
from asyncio import to_thread
from pathlib import Path
from typing import Any, Literal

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
    REST_ADMIN_UPDATE_CHECK_PATH,
    REST_ADMIN_UPDATE_PATH,
)
from hsync_common.time_utils import SECONDS_PER_DAY
from loguru import logger as log
from pydantic import BaseModel, Field, SecretStr
from pydantic import ValidationError as SettingsValidationError

from hsync_server import config, history, server_info, update_check
from hsync_server.activity import SAMPLE_INTERVAL_S, activity
from hsync_server.api.admin import StoreDep, admin_router
from hsync_server.api.authz import bucket_path
from hsync_server.api.connection_manager import bucket_manager
from hsync_server.api.responses import not_found_response
from hsync_server.audit import note
from hsync_server.config import (
    Settings,
    env_name,
    environment_value,
    get_buckets_path,
    get_settings,
    get_ssl_enabled,
    get_update_check,
    running_settings,
)
from hsync_server.constants import HSYNC_VERSION
from hsync_server.exceptions import FileOperationError, ValidationError
from hsync_server.history_maintenance import bounds_with, prune_now
from hsync_server.maintenance import prune_conflicted_copies, prune_orphaned_backups
from hsync_server.rate_limiter import RATE_LIMIT_ADMIN, limiter
from hsync_server.settings_overrides import (
    BYTE_SIZES,
    CATALOGUE,
    GROUPS,
    Apply,
    Group,
    read_overrides,
    write_overrides,
)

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
    admins: int = Field(..., description="Active admin accounts")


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


SettingKind = Literal["boolean", "integer", "number", "bytes", "string", "choice", "secret"]
SettingSource = Literal["default", "environment", "console"]


class ConfigEntry(BaseModel):
    name: str = Field(..., description="Environment variable")
    group: Group
    kind: SettingKind = Field(..., description="Value type; bytes are integers")
    choices: list[str] | None = Field(None, description="Allowed values of a choice")
    minimum: float | None = None
    maximum: float | None = None
    value: Any = Field(..., description="Configured value; secrets are redacted")
    default: Any
    source: SettingSource = Field(
        ...,
        description="Where the value comes from: the environment (or env-file) wins "
        "over the console, which wins over the default",
    )
    fixed: bool = Field(..., description="Critical: changed only in the environment")
    editable: bool = Field(..., description="The console may change it now")
    apply: Apply = Field(..., description="When a change takes effect")
    pending_restart: bool = Field(
        ..., description="Configured value differs from the one the process runs with"
    )
    running_value: Any = Field(None, description="Value in effect, when a restart is pending")
    description: str | None


class ConfigView(BaseModel):
    entries: list[ConfigEntry] = Field(..., description="Grouped, in display order")
    restart_required: bool = Field(..., description="Some change waits for a restart")


class ConfigUpdate(BaseModel):
    values: dict[str, Any] = Field(
        ...,
        description="New values by environment variable; null restores the default",
    )


class ConnectionInfo(BaseModel):
    cid: str
    bucket: str
    account_id: str
    account_name: str
    device_name: str = Field(description="Name the device declares for itself; not unique")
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
    detail: str | None = Field(
        None, description="What the body asked, without secrets (dry run, settings named)"
    )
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


class UpdateInfo(BaseModel):
    current_version: str
    latest_version: str | None = Field(
        None, description="Newest release found by a successful check; null before one"
    )
    update_available: bool = Field(..., description="latest_version is newer than this server")
    release_url: str | None = Field(None, description="Release page of latest_version")
    checked_at: int | None = Field(
        None, description="Last check (Unix UTC), successful or not; null before one"
    )
    failed: bool = Field(..., description="The last check could not read the newest release")
    automatic: bool = Field(
        ..., description="HSYNC_UPDATE_CHECK: checked at startup and every 24 hours"
    )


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
    accounts = await to_thread(store.list_accounts)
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
            admins=sum(1 for a in accounts if a.role == "admin" and a.status == "active"),
        ),
        buckets=len(buckets),
        connections=len(bucket_manager.connections()),
        history_bytes=await to_thread(history.storage_bytes),
    )


def _shown(value: Any) -> Any:
    if isinstance(value, SecretStr):
        return _REDACTED if value.get_secret_value() else None
    return value


def _kind(field: str) -> tuple[SettingKind, list[str] | None]:
    annotation = Settings.model_fields[field].annotation
    if SecretStr in (annotation, *typing.get_args(annotation)):
        return "secret", None
    if field in BYTE_SIZES:
        return "bytes", None
    if typing.get_origin(annotation) is Literal:
        return "choice", [str(arg) for arg in typing.get_args(annotation)]
    if annotation is bool:
        return "boolean", None
    if annotation is int:
        return "integer", None
    if annotation is float:
        return "number", None
    return "string", None


def _bounds(field: str) -> tuple[float | None, float | None]:
    minimum = maximum = None
    for constraint in Settings.model_fields[field].metadata:
        minimum = getattr(constraint, "ge", minimum)
        maximum = getattr(constraint, "le", maximum)
    return minimum, maximum


def config_view(settings: Settings, running: Settings | None, stored: dict[str, Any]) -> ConfigView:
    """Every setting as the operator names it, where it comes from, secrets redacted."""
    entries = []
    for field, spec in sorted(CATALOGUE.items(), key=lambda item: GROUP_ORDER[item[1].group]):
        name = env_name(field)
        info = Settings.model_fields[field]
        if environment_value(name) is not None:
            source: SettingSource = "environment"
        elif spec.editable and name in stored:
            source = "console"
        else:
            source = "default"
        kind, choices = _kind(field)
        minimum, maximum = _bounds(field)
        value = getattr(settings, field)
        pending = (
            spec.apply == "restart" and running is not None and getattr(running, field) != value
        )
        entries.append(
            ConfigEntry(
                name=name,
                group=spec.group,
                kind=kind,
                choices=choices,
                minimum=minimum,
                maximum=maximum,
                value=_shown(value),
                default=_shown(info.get_default(call_default_factory=True)),
                source=source,
                fixed=not spec.editable,
                editable=spec.editable and source != "environment",
                apply=spec.apply,
                pending_restart=pending,
                running_value=_shown(getattr(running, field)) if pending and running else None,
                description=info.description,
            )
        )
    return ConfigView(
        entries=entries,
        restart_required=any(entry.pending_restart for entry in entries),
    )


def _current_view() -> ConfigView:
    return config_view(get_settings(), running_settings(), read_overrides(config.overrides_path()))


_FIELDS_BY_NAME: dict[str, str] = {env_name(field): field for field in CATALOGUE}
GROUP_ORDER: dict[Group, int] = {group: index for index, group in enumerate(GROUPS)}


def _refusal(name: str, value: Any) -> str | None:
    """Why the console may not set *name* to *value*, or ``None`` if it may.

    Whether the value is valid is for ``Settings`` to say, except a blank size:
    in the env-file it means "unset", here it would lift a limit unnoticed.
    """
    field = _FIELDS_BY_NAME.get(name)
    if field is None:
        return "Unknown setting"
    if not CATALOGUE[field].editable:
        return "Changed only in the server environment or env-file"
    if environment_value(name) is not None:
        return f"Set by the environment variable {name}: change it there"
    if field in BYTE_SIZES and isinstance(value, str) and not value.strip():
        return "Enter a size, or 0"
    return None


def _validation_message(message: str, name: str) -> str:
    """A pydantic message without its type prefix or the variable name it repeats."""
    message = message.removeprefix("Value error, ")
    return message.removeprefix(f"{name}: ")


@admin_router.get(REST_ADMIN_CONFIG_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def get_config(request: Request, response: Response) -> ConfigView:
    """Every setting with its value, source and how a change applies; secrets are redacted."""
    return await to_thread(_current_view)


@admin_router.patch(REST_ADMIN_CONFIG_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def update_config(request: Request, response: Response, update: ConfigUpdate) -> ConfigView:
    """Change settings, or restore their default with ``null``; all or nothing.

    The values are stored in ``<state_dir>/settings.json``. Live settings apply
    at once, the others at the next start.
    """
    note(request, settings=",".join(sorted(update.values)))
    return await to_thread(_apply_update, update.values)


# Serializes the read-merge-write of the settings file between concurrent saves.
_update_lock = threading.Lock()


def _apply_update(values: dict[str, Any]) -> ConfigView:
    with _update_lock:
        return _apply_update_locked(values)


def _apply_update_locked(values: dict[str, Any]) -> ConfigView:
    refused = {
        name: reason
        for name, value in values.items()
        if (reason := _refusal(name, value)) is not None
    }
    if refused:
        raise ValidationError("Some settings cannot be changed here", details={"fields": refused})

    path = config.overrides_path()
    # A stored value the environment now overrides is kept: it applies again
    # once the variable is removed from the environment.
    merged = {
        name: value
        for name, value in read_overrides(path).items()
        if name in _FIELDS_BY_NAME and CATALOGUE[_FIELDS_BY_NAME[name]].editable
    }
    for name, value in values.items():
        if value is None:
            merged.pop(name, None)
        else:
            merged[name] = value

    try:
        candidate = Settings(**{_FIELDS_BY_NAME[name]: value for name, value in merged.items()})
    except SettingsValidationError as exc:
        invalid: dict[str, str] = {}
        for error in exc.errors():
            field = str(error["loc"][0]) if error["loc"] else ""
            name = env_name(field)
            invalid.setdefault(name, _validation_message(error["msg"], name))
        raise ValidationError("Some values are not valid", details={"fields": invalid}) from None

    normalized = {name: getattr(candidate, _FIELDS_BY_NAME[name]) for name in merged}
    try:
        write_overrides(path, normalized)
    except OSError as exc:
        log.error(f"[ADMIN] Cannot write the console settings to {path}: {exc}")
        raise FileOperationError(
            f"The settings could not be saved: {exc.strerror or exc}"
        ) from None
    get_settings.cache_clear()
    log.info(f"[ADMIN] Settings changed from the console: {', '.join(sorted(values))}")
    return _current_view()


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
    # One record past the page tells whether another page exists, so a trail
    # that is an exact multiple of *limit* does not end on an empty page.
    records = await to_thread(store.list_audit, limit=limit + 1, before_id=before)
    entries = [AuditEntry.model_validate(record, from_attributes=True) for record in records]
    page = entries[:limit]
    return AuditPage(
        entries=page,
        next_before=page[-1].id if len(entries) > limit else None,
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
# Release check
# =============================================================================


def _update_info(found: update_check.UpdateStatus) -> UpdateInfo:
    return UpdateInfo(
        current_version=HSYNC_VERSION,
        latest_version=found.latest,
        update_available=found.update_available,
        release_url=update_check.release_url(found.latest) if found.latest else None,
        checked_at=None if found.checked_at is None else int(found.checked_at),
        failed=found.failed,
        automatic=get_update_check(),
    )


@admin_router.get(REST_ADMIN_UPDATE_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def get_update(request: Request, response: Response) -> UpdateInfo:
    """The answer of the last release check, without asking GitHub."""
    return _update_info(update_check.status())


@admin_router.post(REST_ADMIN_UPDATE_CHECK_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def check_update(request: Request, response: Response) -> UpdateInfo:
    """Look the newest release up on GitHub now; a failure is reported in ``failed``."""
    return _update_info(await update_check.check_now())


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
            device_name=entry.device_name,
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
        return not_found_response("Connection not found.", "connection_not_found")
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


async def _run_prune(
    request: Request, prune_fn: Any, req: PruneRequest, noun: str
) -> Response | PruneResult:
    note(
        request,
        "dry run" if req.dry_run else "delete",
        bucket=req.bucket or "*",
        older_than_days=req.older_than_days,
    )
    root = _prune_root(req.bucket)
    if root is None:
        return not_found_response("Bucket not found.", "bucket_not_found")
    removed: list[Path] = await to_thread(
        prune_fn,
        buckets_root=root,
        bucket=req.bucket,
        older_than_s=req.older_than_days * SECONDS_PER_DAY,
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
    return await _run_prune(request, prune_conflicted_copies, req, "conflicted copies")


@admin_router.post(REST_ADMIN_PRUNE_BACKUPS_PATH, response_model=PruneResult)
@limiter.limit(RATE_LIMIT_ADMIN)
async def prune_backups(
    request: Request, response: Response, req: PruneRequest
) -> Response | PruneResult:
    """Delete leftover overwrite snapshots (``admin maintenance prune-backups``)."""
    return await _run_prune(request, prune_orphaned_backups, req, "overwrite snapshots")


@admin_router.post(REST_ADMIN_HISTORY_PRUNE_PATH)
@limiter.limit(RATE_LIMIT_ADMIN)
async def prune_history(
    request: Request, response: Response, req: HistoryPruneRequest
) -> HistoryPruneResult:
    """Delete preserved versions past the retention bounds (``admin history prune``)."""
    note(
        request,
        "dry run" if req.dry_run else "delete",
        bucket=req.bucket or "*",
        older_than_days=req.older_than_days,
        max_bytes=req.max_bytes,
    )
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

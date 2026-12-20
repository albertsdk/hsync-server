# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""``hsync-server admin history``: inspect, prune and restore preserved bytes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from hsync_common.time_utils import format_local_minutes

from hsync_server.cli.common import _fail, _require_valid_bucket

history_app = typer.Typer(
    name="history",
    help="Inspect, restore, or prune the bytes kept for overwritten and deleted paths (ADR-0057).",
)


@history_app.command("list")
def history_list(
    bucket: Annotated[
        str | None,
        typer.Option("--bucket", help="Restrict to one bucket (default: every bucket)."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """List the versions the server preserved, newest first."""

    from hsync_server import history

    if bucket is not None:
        _require_valid_bucket(bucket)
    items = [item for name in _history_scope(bucket) for item in history.entries(name)]
    items.sort(key=lambda item: (item.entry["recorded_at"], item.entry_id), reverse=True)
    if as_json:
        typer.echo(
            json.dumps(
                [
                    {
                        "entry_id": item.entry_id,
                        "bucket": item.entry["bucket"],
                        "path": item.entry["relpath"],
                        "size": item.entry["size"],
                        "recorded_at": item.entry["recorded_at"],
                        "reason": item.entry["reason"],
                        "cid": item.entry["cid"],
                    }
                    for item in items
                ],
                indent=2,
                sort_keys=True,
            )
        )
        return
    if not items:
        typer.echo("No preserved versions.")
        return
    for item in items:
        when = format_local_minutes(item.entry["recorded_at"])
        typer.echo(
            f"{item.entry_id}  {when}  {item.entry['bucket']}  {item.entry['reason']:<9}  "
            f"{item.entry['size']:>10} B  {item.entry['relpath']}"
        )
    total = sum(item.entry["size"] for item in items)
    typer.echo(f"\n{len(items)} entr{'y' if len(items) == 1 else 'ies'}, {total} B.")


@history_app.command("prune")
def history_prune(
    bucket: Annotated[
        str | None,
        typer.Option("--bucket", help="Restrict to one bucket (default: every bucket)."),
    ] = None,
    older_than_days: Annotated[
        int | None,
        typer.Option(
            "--older-than-days",
            help="Delete entries older than this (default: the shared retention default).",
            min=0,
        ),
    ] = None,
    max_size_mb: Annotated[
        int | None,
        typer.Option(
            "--max-size",
            help="Byte budget in MB (0 = age bound only; default: the shared quota).",
            min=0,
            metavar="MB",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Report the targets without deleting anything."),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Delete preserved versions past the retention window or the size budget.

    Age is the primary bound; the budget only reacts to a burst (a file rewritten
    repeatedly fits the window but not the disk).
    """
    from hsync_common.disk import BYTES_PER_MB

    from hsync_server import history
    from hsync_server.history_maintenance import PruneBounds, default_bounds, prune_now

    if bucket is not None:
        _require_valid_bucket(bucket)
    defaults = default_bounds()
    bounds = PruneBounds(
        retention_days=defaults.retention_days if older_than_days is None else older_than_days,
        max_bytes=(
            defaults.max_bytes if max_size_mb is None else max_size_mb * BYTES_PER_MB or None
        ),
    )
    report = prune_now(bounds, bucket=bucket, dry_run=dry_run)
    if as_json:
        typer.echo(
            json.dumps(
                {"removed": report.removed, "freed": report.freed, "dry_run": dry_run},
                indent=2,
                sort_keys=True,
            )
        )
        return
    verb = "Would remove" if dry_run else "Removed"
    typer.echo(
        f"{verb} {report.removed} preserved version(s), {report.freed} B "
        f"(store now {history.storage_bytes(bucket)} B)."
    )


@history_app.command("restore")
def history_restore(
    entry_id: Annotated[str, typer.Argument(help="Entry id, as printed by ``history list``.")],
    bucket: Annotated[
        str,
        typer.Option("--bucket", help="Bucket the entry belongs to."),
    ],
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            help="Replace a file that is already at that path (it is preserved first).",
        ),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Put a preserved version back at its path.

    The restored file becomes the server's current version: the deletion marker is
    cleared and a new version is recorded, so peers pick it up on their next cycle
    (a local command broadcasts no live event). The entry itself is kept.
    """
    from hsync_server.config import get_buckets_path
    from hsync_server.maintenance import RestoreStatus, restore_entry

    _require_valid_bucket(bucket)
    bucket_dir = Path(get_buckets_path()) / bucket
    if not bucket_dir.is_dir():
        _fail(f"bucket does not exist: {bucket}")

    outcome = restore_entry(bucket, entry_id, bucket_dir=str(bucket_dir), overwrite=overwrite)
    if as_json:
        typer.echo(
            json.dumps(
                {
                    "status": outcome.status.value,
                    "path": outcome.relpath,
                    "file": outcome.abs_path,
                    "size": outcome.size,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return
    if outcome.status is RestoreStatus.RESTORED:
        typer.echo(f"Restored {outcome.relpath} ({outcome.size} B).")
        return
    if outcome.status is RestoreStatus.UNCHANGED:
        typer.echo(f"{outcome.relpath} already holds these bytes.")
        return
    if outcome.status is RestoreStatus.CONFLICT:
        _fail(f"{outcome.relpath} exists; pass --overwrite to replace it.")
    if outcome.status is RestoreStatus.DAMAGED:
        _fail(f"the preserved copy of {outcome.relpath} does not match its record.")
    if outcome.status is RestoreStatus.MISSING:
        _fail(f"no usable history entry {entry_id} in bucket {bucket}.")
    _fail(f"could not write {outcome.relpath}")


def _history_scope(bucket: str | None) -> list[str]:
    """Buckets the history commands operate on: the requested one, or all."""
    from hsync_server import history

    return [bucket] if bucket is not None else history.buckets()

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""``hsync-server admin maintenance``: opt-in storage cleanup."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer
from hsync_common.time_utils import SECONDS_PER_DAY

from hsync_server.cli.common import _resolve_bucket_root

maintenance_app = typer.Typer(name="maintenance", help="Opt-in storage maintenance.")


def _run_prune(
    prune_fn: Callable[..., list[Path]],
    noun: str,
    bucket: str | None,
    older_than_days: float,
    dry_run: bool,
) -> None:
    """Resolve the target root, run *prune_fn*, echo removals and the summary."""
    root = _resolve_bucket_root(bucket)
    removed = prune_fn(
        buckets_root=root,
        bucket=bucket,
        older_than_s=older_than_days * SECONDS_PER_DAY,
        dry_run=dry_run,
    )
    for path in removed:
        typer.echo(str(path))
    verb = "Would delete" if dry_run else "Deleted"
    typer.echo(f"{verb} {len(removed)} {noun}")


@maintenance_app.command("prune-conflicts")
def maintenance_prune_conflicts(
    older_than_days: Annotated[
        float,
        typer.Option(
            "--older-than-days",
            help="Delete conflicted copies whose mtime is at least this many days old.",
            min=0.0,
        ),
    ],
    bucket: Annotated[
        str | None,
        typer.Option("--bucket", help="Restrict to one bucket (default: every bucket)."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="List the targets without deleting anything."),
    ] = False,
) -> None:
    """Delete conflicted-copy siblings older than the given age (opt-in).

    Only files named by the canonical ``_conflicted_copy_<ts>_`` marker are
    eligible; every removal goes through the same state-consistent delete as the
    REST endpoint (tombstone, hash/version cleanup, directory prune).
    """
    from hsync_server.maintenance import prune_conflicted_copies

    _run_prune(prune_conflicted_copies, "conflicted copy/-ies", bucket, older_than_days, dry_run)


@maintenance_app.command("prune-backups")
def maintenance_prune_backups(
    older_than_days: Annotated[
        float,
        typer.Option(
            "--older-than-days",
            help="Delete overwrite snapshots whose mtime is at least this many days old.",
            min=0.0,
        ),
    ],
    bucket: Annotated[
        str | None,
        typer.Option("--bucket", help="Restrict to one bucket (default: every bucket)."),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="List the targets without deleting anything."),
    ] = False,
) -> None:
    """Delete leftover ``<path>.backup.part.part`` overwrite snapshots (opt-in).

    A snapshot whose primary file is missing is the last complete copy left by an
    interrupted publish, so it is kept; only the residue of a publish that did
    finish is removed.
    """
    from hsync_server.maintenance import prune_orphaned_backups

    _run_prune(prune_orphaned_backups, "overwrite snapshot(s)", bucket, older_than_days, dry_run)

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""``hsync-server admin bucket``: bucket and membership commands."""

from __future__ import annotations

from typing import Annotated

import typer

from hsync_server.cli.accounts import _resolve_client_target
from hsync_server.cli.common import SERVER_RUNNING_HINT, _fail, _require_valid_bucket

bucket_cli_app = typer.Typer(name="bucket", help="Bucket and membership management.")


@bucket_cli_app.command("list")
def bucket_list() -> None:
    """List all buckets (FS ∪ membership)."""
    from hsync_server.auth_store import get_auth_store
    from hsync_server.config import get_auth_db_path, get_buckets_path

    store = get_auth_store()
    buckets = store.list_all_buckets()
    if not buckets:
        # Name both roots: an empty list is almost always a wrong data tree
        # (e.g. the conffile was not read), not an empty installation.
        typer.echo(f"(no buckets in {get_buckets_path()}, memberships in {get_auth_db_path()})")
        return
    for b in buckets:
        owner = b["owner"]
        owner_str = f"{owner['name']} ({owner['id']})" if owner else "(orphan)"
        members_str = ", ".join(m["name"] for m in b["members"]) or "(none)"
        disk = "on-disk" if b["on_disk"] else "ghost"
        typer.echo(f"{b['name']:20s}  {disk:8s}  owner={owner_str}  members=[{members_str}]")


@bucket_cli_app.command("create")
def bucket_create(
    bucket: Annotated[
        str,
        typer.Option("--bucket", help="Bucket name."),
    ],
) -> None:
    """Create a new bucket. The built-in admin account becomes its owner."""
    from hsync_server.auth_store import BUILTIN_ADMIN_ID, get_auth_store
    from hsync_server.bucket_provisioning import create_bucket
    from hsync_server.config import get_auth_db_path
    from hsync_server.exceptions import (
        ConflictError,
        DeleteError,
        InvalidBucketNameError,
    )

    # The owner row references the built-in admin, so the account must exist
    # in the database this command opened. It is created by the server's first
    # start: without it, creating the bucket would fail on the foreign key.
    if get_auth_store().get_account(BUILTIN_ADMIN_ID) is None:
        _fail(
            f"no built-in admin account in {get_auth_db_path()}: start the "
            "server once (systemctl start hsync-server) and run this as root so "
            "it reads the packaged conffile."
        )

    try:
        create_bucket(
            bucket,
            owner_account_id=BUILTIN_ADMIN_ID,
            owner_name="admin",
        )
    except (ConflictError, DeleteError, InvalidBucketNameError) as exc:
        _fail(str(exc))
    typer.echo(f"Bucket created: {bucket}")


@bucket_cli_app.command("delete")
def bucket_delete(
    bucket: Annotated[str, typer.Option("--bucket", help="Bucket name.")],
    db_only: Annotated[
        bool,
        typer.Option(
            "--db-only",
            help="Remove only the DB rows (cleanup of ghost buckets whose directory no longer exists).",
        ),
    ] = False,
) -> None:
    """Delete a bucket and all its contents."""
    from hsync_server.bucket_provisioning import delete_bucket
    from hsync_server.exceptions import BucketNotFoundError, DeleteError
    from hsync_server.instance_lock import ServerAlreadyRunningError, exclusive_state_access

    try:
        with exclusive_state_access():
            delete_bucket(bucket, delete_files=not db_only)
    except ServerAlreadyRunningError as exc:
        _fail(f"{exc} {SERVER_RUNNING_HINT}")
    except OSError as exc:
        _fail(str(exc))
    except (BucketNotFoundError, DeleteError) as exc:
        _fail(str(exc))
    typer.echo(f"Bucket deleted: {bucket}")


@bucket_cli_app.command("grant")
def bucket_grant(
    bucket: Annotated[str, typer.Option("--bucket")],
    client: Annotated[str, typer.Option("--client", help="Account name or id.")],
) -> None:
    """Grant membership to an account on a bucket."""
    _require_valid_bucket(bucket)
    from hsync_server.auth_store import (
        BUILTIN_ADMIN_ID,
        ConflictError,
        ForbiddenError,
        get_auth_store,
    )

    store = get_auth_store()
    # CLI operates as admin (filesystem authority).
    target = _resolve_client_target(client)
    try:
        store.grant_member(bucket, target, BUILTIN_ADMIN_ID, caller_is_admin=True)
    except (ConflictError, ForbiddenError) as e:
        _fail(str(e))
    typer.echo(f"Granted: {target.name} → member of {bucket}")


@bucket_cli_app.command("revoke")
def bucket_revoke(
    bucket: Annotated[str, typer.Option("--bucket")],
    client: Annotated[str, typer.Option("--client", help="Account name or id.")],
) -> None:
    """Revoke membership from a bucket."""
    _require_valid_bucket(bucket)
    from hsync_server.auth_store import (
        BUILTIN_ADMIN_ID,
        ConflictError,
        ForbiddenError,
        TargetNotFoundError,
        get_auth_store,
    )

    store = get_auth_store()
    target = _resolve_client_target(client)
    try:
        store.revoke_member(bucket, target.id, BUILTIN_ADMIN_ID, caller_is_admin=True)
    except (ConflictError, ForbiddenError, TargetNotFoundError) as e:
        _fail(str(e))
    typer.echo(f"Revoked: {target.name} from {bucket}")


@bucket_cli_app.command("set-owner")
def bucket_set_owner(
    bucket: Annotated[str, typer.Option("--bucket")],
    client: Annotated[str, typer.Option("--client", help="Account name or id.")],
) -> None:
    """Set or transfer bucket ownership."""
    _require_valid_bucket(bucket)
    from pathlib import Path

    from hsync_server.auth_store import (
        BUILTIN_ADMIN_ID,
        ConflictError,
        ForbiddenError,
        get_auth_store,
    )
    from hsync_server.config import get_buckets_path

    store = get_auth_store()
    target = _resolve_client_target(client)

    bucket_dir = Path(get_buckets_path()) / bucket
    if not bucket_dir.exists():
        _fail("bucket directory does not exist")

    current_owner = store.get_owner(bucket)
    try:
        if current_owner is None:
            store.reclaim_orphan(bucket, target, caller_is_admin=True)
            action = "reclaimed"
        else:
            store.transfer_owner(bucket, target, BUILTIN_ADMIN_ID, caller_is_admin=True)
            action = "transferred"
    except (ConflictError, ForbiddenError) as e:
        _fail(str(e))
    typer.echo(f"Ownership {action}: {bucket} → {target.name}")

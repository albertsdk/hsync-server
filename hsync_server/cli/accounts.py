# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""``hsync-server admin client``: account lifecycle commands."""

from __future__ import annotations

from contextlib import nullcontext
from typing import TYPE_CHECKING, Annotated

import typer

from hsync_server.cli.common import SERVER_RUNNING_HINT, _exit_account_not_found, _fail
from hsync_server.constants import ACCOUNT_ID_LEN

if TYPE_CHECKING:
    from hsync_server.auth_store import AccountRow

client_app = typer.Typer(name="client", help="Account management.")


def _resolve_account_target(name: str | None = None, account_id: str | None = None) -> AccountRow:
    """Resolve exactly one of ``name``/``account_id`` to its account row.

    Shared by the commands that accept ``--name``/``--id`` and by those that
    take a single bare ``--client`` value (see :func:`_resolve_client_target`).
    """
    from hsync_server.auth_store import TargetNotFoundError, get_auth_store

    if (name is None) == (account_id is None):
        _fail("provide exactly one of --name or --id")
    try:
        return get_auth_store().resolve_target(account_id, name)
    except TargetNotFoundError:
        _exit_account_not_found()


def _cli_parse_expiry(expires_at: str | None, valid_days: int | None) -> int | None:
    """Parse expires_at or valid_days into a Unix UTC timestamp."""
    from hsync_server.auth_store import parse_expiry

    try:
        return parse_expiry(expires_at, valid_days)
    except ValueError as e:
        _fail(str(e))


def _resolve_account_id(name: str | None, account_id: str | None) -> str:
    """Resolve --name or --id to an account id."""
    return _resolve_account_target(name, account_id).id


def _resolve_client_target(client: str) -> AccountRow:
    """Resolve a --client value (account id or name) to an account.

    A value with the account-id length (``ACCOUNT_ID_LEN``) is treated as an id,
    anything else as a name.
    """
    is_id = len(client) == ACCOUNT_ID_LEN and client.isalnum()
    return _resolve_account_target(
        None if is_id else client,
        client if is_id else None,
    )


@client_app.command("add")
def client_add(
    name: Annotated[str, typer.Option("--name", help="Account name.")],
    role: Annotated[str, typer.Option("--role", help="Role: admin or client.")] = "client",
    valid_days: Annotated[int | None, typer.Option("--valid-days", min=1)] = None,
    expires_at: Annotated[str | None, typer.Option("--expires-at", help="RFC3339 UTC.")] = None,
) -> None:
    """Create a new account. The token is printed once."""
    from hsync_server.auth_store import ConflictError, get_auth_store, validate_name

    try:
        validate_name(name)
    except ValueError as e:
        _fail(str(e))

    if role not in ("admin", "client"):
        _fail("role must be 'admin' or 'client'")

    expiry = _cli_parse_expiry(expires_at, valid_days)
    store = get_auth_store()
    try:
        aid, token = store.create_account(name, role, expiry)
    except ConflictError as e:
        _fail(str(e))

    typer.echo(f"Account created: id={aid}, name={name}, role={role}")
    typer.echo(f"Token (save now, not recoverable): {token}")


@client_app.command("list")
def client_list() -> None:
    """List all accounts."""
    from hsync_server.auth_store import get_auth_store
    from hsync_server.config import get_auth_db_path

    store = get_auth_store()
    accounts = store.list_accounts()
    if not accounts:
        # Name the DB: an empty list almost always means a different data tree,
        # not an installation without accounts (the server always creates one).
        typer.echo(f"(no accounts in {get_auth_db_path()})")
        return
    for a in accounts:
        typer.echo(
            f"{a.id}  {a.name:20s}  {a.role:7s}  {a.status:8s}  "
            f"gen={a.key_generation}  prefix={a.key_prefix}  "
            f"exp={a.key_expires_at or '-'}"
        )


@client_app.command("rotate-key")
def client_rotate_key(
    name: Annotated[str | None, typer.Option("--name")] = None,
    account_id: Annotated[str | None, typer.Option("--id")] = None,
    grace: Annotated[int | None, typer.Option("--grace", min=1)] = None,
    valid_days: Annotated[int | None, typer.Option("--valid-days", min=1)] = None,
    expires_at: Annotated[str | None, typer.Option("--expires-at")] = None,
) -> None:
    """Rotate an account's key. The new token is printed once."""
    from hsync_server.auth_store import TargetNotFoundError, check_grace, get_auth_store

    aid = _resolve_account_id(name, account_id)
    expiry = _cli_parse_expiry(expires_at, valid_days)
    try:
        check_grace(grace)
    except ValueError as e:
        _fail(str(e))
    store = get_auth_store()
    try:
        token = store.rotate_key(aid, grace_seconds=grace, expires_at=expiry)
    except TargetNotFoundError:
        _exit_account_not_found()
    typer.echo(f"Token (save now, not recoverable): {token}")


@client_app.command("set-expiry")
def client_set_expiry(
    name: Annotated[str | None, typer.Option("--name")] = None,
    account_id: Annotated[str | None, typer.Option("--id")] = None,
    valid_days: Annotated[int | None, typer.Option("--valid-days", min=1)] = None,
    expires_at: Annotated[str | None, typer.Option("--expires-at")] = None,
    none: Annotated[bool, typer.Option("--none", help="Remove expiry.")] = False,
) -> None:
    """Set, extend, or remove the key expiry."""
    from hsync_server.auth_store import TargetNotFoundError, get_auth_store

    aid = _resolve_account_id(name, account_id)
    if none:
        expiry = None
    else:
        expiry = _cli_parse_expiry(expires_at, valid_days)
        if expiry is None:
            _fail("provide --valid-days, --expires-at, or --none")
    store = get_auth_store()
    try:
        store.set_expiry(aid, expiry)
    except TargetNotFoundError:
        _exit_account_not_found()
    typer.echo(f"Expiry set: {expiry or 'none'}")


@client_app.command("disable")
def client_disable(
    name: Annotated[str | None, typer.Option("--name")] = None,
    account_id: Annotated[str | None, typer.Option("--id")] = None,
    force: Annotated[bool, typer.Option("--force", help="Allow disabling the last admin.")] = False,
) -> None:
    """Disable an account."""
    from hsync_server.auth_store import ConflictError, TargetNotFoundError, get_auth_store

    aid = _resolve_account_id(name, account_id)
    store = get_auth_store()
    try:
        store.disable(aid, force=force)
    except TargetNotFoundError:
        _exit_account_not_found()
    except ConflictError as e:
        _fail(f"{e} (use --force to override)" if e.reason == "last_admin" else str(e))
    typer.echo(f"Disabled: {aid}")


@client_app.command("enable")
def client_enable(
    name: Annotated[str | None, typer.Option("--name")] = None,
    account_id: Annotated[str | None, typer.Option("--id")] = None,
) -> None:
    """Enable a disabled account."""
    from hsync_server.auth_store import TargetNotFoundError, get_auth_store

    aid = _resolve_account_id(name, account_id)
    store = get_auth_store()
    try:
        store.enable(aid)
    except TargetNotFoundError:
        _exit_account_not_found()
    typer.echo(f"Enabled: {aid}")


@client_app.command("set-role")
def client_set_role(
    role: Annotated[str, typer.Option("--role", help="Role: admin or client.")],
    name: Annotated[str | None, typer.Option("--name")] = None,
    account_id: Annotated[str | None, typer.Option("--id")] = None,
    force: Annotated[bool, typer.Option("--force", help="Allow demoting the last admin.")] = False,
) -> None:
    """Make an account an admin or a client."""
    from hsync_server.auth_store import ConflictError, TargetNotFoundError, get_auth_store

    if role not in ("admin", "client"):
        _fail("role must be 'admin' or 'client'")
    aid = _resolve_account_id(name, account_id)
    try:
        get_auth_store().set_role(aid, role, force=force)
    except TargetNotFoundError:
        _exit_account_not_found()
    except ConflictError as e:
        _fail(f"{e} (use --force to override)" if e.reason == "last_admin" else str(e))
    typer.echo(f"Role set: {aid} → {role}")


@client_app.command("remove")
def client_remove(
    name: Annotated[str | None, typer.Option("--name")] = None,
    account_id: Annotated[str | None, typer.Option("--id")] = None,
    cascade: Annotated[bool, typer.Option("--cascade", help="Delete owned buckets.")] = False,
    force: Annotated[bool, typer.Option("--force", help="Allow removing the last admin.")] = False,
) -> None:
    """Delete an account."""
    from hsync_server.auth_store import ConflictError, TargetNotFoundError, get_auth_store
    from hsync_server.instance_lock import ServerAlreadyRunningError, exclusive_state_access

    aid = _resolve_account_id(name, account_id)
    store = get_auth_store()
    try:
        # Only a cascade drops bucket state the serving process caches.
        with exclusive_state_access() if cascade else nullcontext():
            store.delete_account(aid, cascade=cascade, force=force)
    except ServerAlreadyRunningError as exc:
        _fail(f"{exc} {SERVER_RUNNING_HINT}")
    except OSError as exc:
        _fail(str(exc))
    except TargetNotFoundError:
        _exit_account_not_found()
    except ConflictError as e:
        _fail(f"{e} (use --force to override)" if e.reason == "last_admin" else str(e))
    typer.echo(f"Deleted: {aid}")

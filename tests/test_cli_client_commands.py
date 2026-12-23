# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Characterization tests for the ``admin client`` account commands."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from hsync_server import __main__ as cli
from hsync_server.auth_store import BUILTIN_ADMIN_ID, get_auth_store

runner = CliRunner()


def _add(name: str, *extra: str) -> str:
    result = runner.invoke(cli.app, ["admin", "client", "add", "--name", name, *extra])
    assert result.exit_code == 0, result.output
    for line in result.stdout.splitlines():
        if line.startswith("Account created: id="):
            return line.split("id=", 1)[1].split(",", 1)[0]
    raise AssertionError(result.stdout)


def test_add_prints_the_token_once_and_sets_the_expiry() -> None:
    result = runner.invoke(
        cli.app,
        ["admin", "client", "add", "--name", "alice", "--valid-days", "5"],
    )

    assert result.exit_code == 0, result.output
    assert "Account created: id=" in result.stdout
    assert "name=alice, role=client" in result.stdout
    assert "Token (save now, not recoverable): " in result.stdout
    account = get_auth_store().resolve_target(None, "alice")
    assert account.role == "client"
    assert account.key_expires_at is not None


def test_add_rejects_an_invalid_name_role_and_duplicate() -> None:
    bad_name = runner.invoke(cli.app, ["admin", "client", "add", "--name", "bad name"])
    assert bad_name.exit_code == 1
    assert "Error:" in (bad_name.output + bad_name.stderr)

    bad_role = runner.invoke(cli.app, ["admin", "client", "add", "--name", "bob", "--role", "root"])
    assert bad_role.exit_code == 1
    assert "role must be 'admin' or 'client'" in (bad_role.output + bad_role.stderr)

    _add("alice")
    duplicate = runner.invoke(cli.app, ["admin", "client", "add", "--name", "alice"])
    assert duplicate.exit_code == 1
    assert "Error:" in (duplicate.output + duplicate.stderr)


def test_list_shows_a_created_account() -> None:
    _add("alice")

    result = runner.invoke(cli.app, ["admin", "client", "list"])

    assert result.exit_code == 0, result.output
    assert "alice" in result.stdout
    assert "client" in result.stdout
    assert "active" in result.stdout


def test_rotate_key_prints_a_new_token() -> None:
    alice = _add("alice")
    before = get_auth_store().get_account(alice).key_generation

    result = runner.invoke(cli.app, ["admin", "client", "rotate-key", "--name", "alice"])

    assert result.exit_code == 0, result.output
    assert "Token (save now, not recoverable): " in result.stdout
    assert get_auth_store().get_account(alice).key_generation == before + 1


def test_rotate_key_requires_an_identifier_and_an_existing_account() -> None:
    missing_selector = runner.invoke(cli.app, ["admin", "client", "rotate-key"])
    assert missing_selector.exit_code == 1
    assert "provide exactly one of --name or --id" in (
        missing_selector.output + missing_selector.stderr
    )

    _add("alice")
    both = runner.invoke(
        cli.app,
        ["admin", "client", "rotate-key", "--name", "alice", "--id", "x" * 16],
    )
    assert both.exit_code == 1

    unknown = runner.invoke(cli.app, ["admin", "client", "rotate-key", "--name", "ghost"])
    assert unknown.exit_code == 1
    assert "account not found" in (unknown.output + unknown.stderr)


def test_set_expiry_sets_and_clears() -> None:
    alice = _add("alice")

    set_result = runner.invoke(
        cli.app, ["admin", "client", "set-expiry", "--name", "alice", "--valid-days", "3"]
    )
    assert set_result.exit_code == 0, set_result.output
    assert "Expiry set: " in set_result.stdout
    assert get_auth_store().get_account(alice).key_expires_at is not None

    clear_result = runner.invoke(
        cli.app, ["admin", "client", "set-expiry", "--name", "alice", "--none"]
    )
    assert clear_result.exit_code == 0, clear_result.output
    assert "Expiry set: none" in clear_result.stdout
    assert get_auth_store().get_account(alice).key_expires_at is None


def test_set_expiry_requires_an_option() -> None:
    _add("alice")

    result = runner.invoke(cli.app, ["admin", "client", "set-expiry", "--name", "alice"])

    assert result.exit_code == 1
    assert "provide --valid-days, --expires-at, or --none" in (result.output + result.stderr)


def test_disable_and_enable() -> None:
    alice = _add("alice")

    disabled = runner.invoke(cli.app, ["admin", "client", "disable", "--name", "alice"])
    assert disabled.exit_code == 0, disabled.output
    assert f"Disabled: {alice}" in disabled.stdout
    assert get_auth_store().get_account(alice).status == "disabled"

    enabled = runner.invoke(cli.app, ["admin", "client", "enable", "--name", "alice"])
    assert enabled.exit_code == 0, enabled.output
    assert f"Enabled: {alice}" in enabled.stdout
    assert get_auth_store().get_account(alice).status == "active"


def test_disabling_the_last_admin_requires_force() -> None:
    refused = runner.invoke(cli.app, ["admin", "client", "disable", "--id", BUILTIN_ADMIN_ID])
    assert refused.exit_code == 1
    assert "use --force to override" in (refused.output + refused.stderr)

    forced = runner.invoke(
        cli.app, ["admin", "client", "disable", "--id", BUILTIN_ADMIN_ID, "--force"]
    )
    assert forced.exit_code == 0, forced.output
    assert get_auth_store().get_account(BUILTIN_ADMIN_ID).status == "disabled"


def test_remove_deletes_the_account_and_rejects_unknown() -> None:
    alice = _add("alice")

    removed = runner.invoke(cli.app, ["admin", "client", "remove", "--name", "alice"])
    assert removed.exit_code == 0, removed.output
    assert f"Deleted: {alice}" in removed.stdout
    assert get_auth_store().get_account(alice) is None

    unknown = runner.invoke(cli.app, ["admin", "client", "remove", "--name", "ghost"])
    assert unknown.exit_code == 1
    assert "account not found" in (unknown.output + unknown.stderr)


def test_removing_the_last_admin_suggests_force() -> None:
    ops = _add("ops", "--role", "admin")
    assert (
        runner.invoke(cli.app, ["admin", "client", "disable", "--id", BUILTIN_ADMIN_ID]).exit_code
        == 0
    )

    refused = runner.invoke(cli.app, ["admin", "client", "remove", "--name", "ops"])
    assert refused.exit_code == 1
    assert "use --force to override" in (refused.output + refused.stderr)

    forced = runner.invoke(cli.app, ["admin", "client", "remove", "--name", "ops", "--force"])
    assert forced.exit_code == 0, forced.output
    assert get_auth_store().get_account(ops) is None


def test_removing_the_builtin_admin_is_refused_without_a_force_hint() -> None:
    refused = runner.invoke(cli.app, ["admin", "client", "remove", "--id", BUILTIN_ADMIN_ID])
    assert refused.exit_code == 1
    output = refused.output + refused.stderr
    assert "built-in admin" in output
    assert "--force" not in output


def test_remove_of_an_owner_requires_cascade() -> None:
    import hsync_server.config as config

    alice = _add("alice")
    assert (
        runner.invoke(cli.app, ["admin", "bucket", "create", "--bucket", "photos"]).exit_code == 0
    )
    assert (
        runner.invoke(
            cli.app, ["admin", "bucket", "set-owner", "--bucket", "photos", "--client", "alice"]
        ).exit_code
        == 0
    )

    refused = runner.invoke(cli.app, ["admin", "client", "remove", "--name", "alice"])
    assert refused.exit_code == 1
    assert "Error:" in (refused.output + refused.stderr)

    cascaded = runner.invoke(cli.app, ["admin", "client", "remove", "--name", "alice", "--cascade"])
    assert cascaded.exit_code == 0, cascaded.output
    assert f"Deleted: {alice}" in cascaded.stdout
    assert get_auth_store().get_account(alice) is None
    assert not (Path(config.get_buckets_path()) / "photos").exists()


def test_cascading_remove_refuses_while_a_server_is_serving() -> None:
    from hsync_server.instance_lock import acquire_instance_lock, release_instance_lock

    alice = _add("alice")
    fd = acquire_instance_lock()
    try:
        cascade = runner.invoke(
            cli.app, ["admin", "client", "remove", "--name", "alice", "--cascade"]
        )
        assert cascade.exit_code == 1
        assert "already serving" in (cascade.output + cascade.stderr)
        assert get_auth_store().get_account(alice) is not None

        # Without --cascade no bucket state is dropped: it runs alongside.
        plain = runner.invoke(cli.app, ["admin", "client", "remove", "--name", "alice"])
        assert plain.exit_code == 0, plain.output
    finally:
        release_instance_lock(fd)


def test_set_role_promotes_and_demotes() -> None:
    alice = _add("alice")

    promoted = runner.invoke(
        cli.app, ["admin", "client", "set-role", "--name", "alice", "--role", "admin"]
    )
    assert promoted.exit_code == 0, promoted.output
    assert f"Role set: {alice} → admin" in promoted.stdout
    assert get_auth_store().get_account(alice).role == "admin"

    demoted = runner.invoke(
        cli.app, ["admin", "client", "set-role", "--name", "alice", "--role", "client"]
    )
    assert demoted.exit_code == 0, demoted.output
    assert get_auth_store().get_account(alice).role == "client"


def test_set_role_refuses_an_unknown_role_and_the_builtin_admin() -> None:
    bad = runner.invoke(
        cli.app, ["admin", "client", "set-role", "--id", BUILTIN_ADMIN_ID, "--role", "root"]
    )
    assert bad.exit_code == 1
    _add("bob", "--role", "admin")
    builtin = runner.invoke(
        cli.app, ["admin", "client", "set-role", "--id", BUILTIN_ADMIN_ID, "--role", "client"]
    )
    assert builtin.exit_code == 1
    assert "built-in admin" in (builtin.output + builtin.stderr)


def test_a_past_expiry_is_refused() -> None:
    result = runner.invoke(
        cli.app,
        ["admin", "client", "add", "--name", "late", "--expires-at", "2001-01-01T00:00:00Z"],
    )
    assert result.exit_code == 1
    assert "future" in (result.output + result.stderr)

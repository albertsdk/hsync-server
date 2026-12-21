# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Typer application tree: the root app and its ``admin`` sub-commands."""

from __future__ import annotations

import typer

from hsync_server.cli.accounts import client_app
from hsync_server.cli.buckets import bucket_cli_app
from hsync_server.cli.history import history_app
from hsync_server.cli.maintenance import maintenance_app
from hsync_server.cli.privileges import drop_root_privileges
from hsync_server.cli.tls import tls_app

app = typer.Typer(
    name="hsync-server",
    help="HSYNC Server - HTTP-based file synchronization server",
    add_completion=False,
    rich_markup_mode="rich",
)

admin_app = typer.Typer(
    name="admin",
    help="Local administration commands (filesystem authority, no key required).",
    add_completion=False,
    rich_markup_mode="rich",
)


@admin_app.callback()
def _admin_callback() -> None:
    """Run every admin command as the owner of the server's data (see privileges)."""
    drop_root_privileges()


app.add_typer(admin_app, name="admin")
admin_app.add_typer(client_app, name="client")
admin_app.add_typer(bucket_cli_app, name="bucket")
admin_app.add_typer(tls_app, name="tls")
admin_app.add_typer(maintenance_app, name="maintenance")
admin_app.add_typer(history_app, name="history")

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Characterization tests for the ``admin maintenance`` prune commands.

The prune functions themselves are covered by ``test_maintenance.py``; these pin
the CLI wiring: root/bucket resolution, threshold conversion, dry-run wording and
the exit-1 path for an unsafe bucket or missing root.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

import hsync_server.config as config
import hsync_server.maintenance as maintenance
from hsync_server import __main__ as cli
from hsync_server.constants import BACKUP_SUFFIX

runner = CliRunner()


def _patch(monkeypatch: pytest.MonkeyPatch, name: str, result: list[Path]) -> dict[str, object]:
    calls: dict[str, object] = {}

    def fake(**kwargs: object) -> list[Path]:
        calls.update(kwargs)
        return result

    monkeypatch.setattr(maintenance, name, fake)
    return calls


def test_prune_conflicts_dry_run_lists_removals(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch(monkeypatch, "prune_conflicted_copies", [Path("/b/photos/a (conflicted).txt")])

    result = runner.invoke(
        cli.app,
        ["admin", "maintenance", "prune-conflicts", "--older-than-days", "1", "--dry-run"],
    )

    assert result.exit_code == 0, result.output
    assert "/b/photos/a (conflicted).txt" in result.stdout
    assert "Would delete 1 conflicted copy/-ies" in result.stdout
    assert calls["older_than_s"] == 86400.0
    assert calls["dry_run"] is True
    assert calls["bucket"] is None


def test_prune_conflicts_restricts_to_a_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch(monkeypatch, "prune_conflicted_copies", [])
    (Path(config.get_buckets_path()) / "photos").mkdir()

    result = runner.invoke(
        cli.app,
        ["admin", "maintenance", "prune-conflicts", "--older-than-days", "2", "--bucket", "photos"],
    )

    assert result.exit_code == 0, result.output
    assert "Deleted 0 conflicted copy/-ies" in result.stdout
    assert calls["bucket"] == "photos"
    assert calls["older_than_s"] == 2 * 86400.0


def test_prune_backups_dry_run_lists_removals(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch(monkeypatch, "prune_orphaned_backups", [Path(f"/b/photos/a.txt{BACKUP_SUFFIX}")])

    result = runner.invoke(
        cli.app,
        ["admin", "maintenance", "prune-backups", "--older-than-days", "0", "--dry-run"],
    )

    assert result.exit_code == 0, result.output
    assert f"/b/photos/a.txt{BACKUP_SUFFIX}" in result.stdout
    assert "Would delete 1 overwrite snapshot(s)" in result.stdout
    assert calls["older_than_s"] == 0.0


def test_maintenance_rejects_an_invalid_bucket() -> None:
    result = runner.invoke(
        cli.app,
        ["admin", "maintenance", "prune-conflicts", "--older-than-days", "1", "--bucket", "../etc"],
    )

    assert result.exit_code == 1
    assert "invalid bucket name" in (result.output + result.stderr)


def test_maintenance_rejects_a_missing_buckets_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    missing = tmp_path / "absent"
    monkeypatch.setattr(config, "get_buckets_path", lambda: str(missing))

    result = runner.invoke(
        cli.app, ["admin", "maintenance", "prune-conflicts", "--older-than-days", "1"]
    )

    assert result.exit_code == 1
    assert "buckets root does not exist" in (result.output + result.stderr)

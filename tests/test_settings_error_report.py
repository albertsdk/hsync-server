# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""An invalid ``HSYNC_*`` value is reported by name, without the admin key."""

import os
import subprocess
import sys

import pytest
from pydantic import ValidationError

from hsync_server import __main__ as cli
from hsync_server.config import Settings

BAD_ADMIN_KEY = "Zq7KEYxx"
SERVE: list[str] = []
ADMIN = ["admin", "client", "list"]


def _run_server(tmp_path, extra_env, args, *, target="-m") -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("HSYNC_")}
    env |= {
        "HOME": str(tmp_path),
        "NO_COLOR": "1",
        "HSYNC_BUCKETS": str(tmp_path / "buckets"),
        "HSYNC_STATE_DIR": str(tmp_path / "state"),
    }
    command = ["-m", "hsync_server", *args] if target == "-m" else ["-c", target]
    return subprocess.run(
        [sys.executable, *command],
        capture_output=True,
        text=True,
        env=env | extra_env,
        cwd=tmp_path,
        timeout=60,
    )


def test_the_validation_error_hides_the_admin_key(monkeypatch):
    monkeypatch.setenv("HSYNC_ADMIN_KEY", BAD_ADMIN_KEY)
    with pytest.raises(ValidationError) as caught:
        Settings()
    assert BAD_ADMIN_KEY not in str(caught.value)
    assert BAD_ADMIN_KEY not in repr(caught.value)


def test_an_asgi_import_hides_the_admin_key(tmp_path):
    """``uvicorn hsync_server.main:app`` bypasses the CLI and its error report."""
    env = {"HSYNC_ADMIN_KEY": BAD_ADMIN_KEY}
    result = _run_server(tmp_path, env, [], target="import hsync_server.main")
    assert result.returncode != 0
    assert "HSYNC_ADMIN_KEY must be exactly 64" in result.stderr
    assert BAD_ADMIN_KEY not in result.stdout + result.stderr


@pytest.mark.parametrize("args", [SERVE, ADMIN], ids=["serve", "admin"])
def test_a_bad_admin_key_ends_the_command_with_one_line(tmp_path, args):
    result = _run_server(tmp_path, {"HSYNC_ADMIN_KEY": BAD_ADMIN_KEY}, args)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "Error: invalid configuration: HSYNC_ADMIN_KEY must be exactly 64" in result.stderr
    assert "Traceback" not in output
    assert BAD_ADMIN_KEY not in output


@pytest.mark.parametrize("args", [SERVE, ADMIN], ids=["serve", "admin"])
def test_every_invalid_variable_is_named(tmp_path, args):
    env = {"HSYNC_WS_AUTH_TIMEOUT": "abc", "HSYNC_PORT": "xyz"}
    result = _run_server(tmp_path, env, args)
    assert result.returncode == 1
    assert "HSYNC_WS_AUTH_TIMEOUT: Input should be a valid" in result.stderr
    assert "HSYNC_PORT: Input should be a valid" in result.stderr


def test_an_unrelated_error_keeps_its_traceback(monkeypatch):
    def fail():
        raise ValueError("unrelated")

    monkeypatch.setattr(cli, "app", fail)
    monkeypatch.setattr(cli.atexit, "register", lambda _callback: None)
    with pytest.raises(ValueError, match="unrelated"):
        cli.run()

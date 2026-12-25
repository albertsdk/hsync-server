# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Tests for the single-process instance lock."""

from __future__ import annotations

import errno
import os
import subprocess
import sys

import pytest

from hsync_server.instance_lock import (
    ServerAlreadyRunningError,
    acquire_instance_lock,
    instance_lock_path,
    release_instance_lock,
)

_PROBE = (
    "import fcntl, os, sys; "
    "fd = os.open(sys.argv[1], os.O_RDONLY); "
    "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)"
)


def test_lock_lives_in_the_server_state_dir_outside_the_db_glob():
    path = instance_lock_path()
    assert path.parent.name == "server"
    assert path.suffix != ".db"


def test_second_acquisition_is_refused_while_held():
    fd = acquire_instance_lock()
    try:
        with pytest.raises(ServerAlreadyRunningError, match="already serving"):
            acquire_instance_lock()
    finally:
        release_instance_lock(fd)
    release_instance_lock(acquire_instance_lock())


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses file permissions")
def test_a_lock_file_the_service_cannot_write_still_locks():
    """A root admin CLI may create the file first: the service must still start."""
    release_instance_lock(acquire_instance_lock())
    path = instance_lock_path()
    assert path.stat().st_mode & 0o777 == 0o644
    path.chmod(0o444)
    try:
        release_instance_lock(acquire_instance_lock())
    finally:
        path.chmod(0o644)


def test_another_process_is_refused_while_held():
    fd = acquire_instance_lock()
    try:
        probe = subprocess.run(
            [
                sys.executable,
                "-c",
                _PROBE,
                str(instance_lock_path()),
            ],
            capture_output=True,
            check=False,
        )
        assert probe.returncode != 0
        assert b"BlockingIOError" in probe.stderr
    finally:
        release_instance_lock(fd)


def test_a_filesystem_without_locks_is_not_reported_as_a_running_server(monkeypatch):
    def refuse(_fd):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr("hsync_server.instance_lock.try_lock", refuse)
    with pytest.raises(OSError, match="No locks available"):
        acquire_instance_lock()


def test_lifespan_holds_the_lock_while_serving_and_releases_it(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager

    from fastapi import FastAPI

    from hsync_server import main as app_main

    @asynccontextmanager
    async def _no_state():
        yield

    monkeypatch.setattr(app_main, "_serve", _no_state)
    app = FastAPI()

    async def _run() -> None:
        async with app_main.lifespan(app):
            with pytest.raises(ServerAlreadyRunningError):
                async with app_main.lifespan(app):
                    pytest.fail("a second serving process must not start")

    asyncio.run(_run())
    release_instance_lock(acquire_instance_lock())


def test_lifespan_releases_the_lock_when_startup_fails(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager

    from fastapi import FastAPI

    from hsync_server import main as app_main

    @asynccontextmanager
    async def _broken():
        raise RuntimeError("startup failed")
        yield  # pragma: no cover

    monkeypatch.setattr(app_main, "_serve", _broken)

    async def _run() -> None:
        async with app_main.lifespan(FastAPI()):
            pass  # pragma: no cover

    with pytest.raises(RuntimeError, match="startup failed"):
        asyncio.run(_run())
    release_instance_lock(acquire_instance_lock())

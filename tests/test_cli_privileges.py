# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""The admin CLI run as root switches to the owner of the server's data."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from hsync_server.cli import privileges

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX privileges only")


@pytest.fixture
def calls(monkeypatch):
    """Record the privilege syscalls instead of performing them."""
    recorded: list[tuple] = []
    monkeypatch.setattr(
        os, "initgroups", lambda name, gid: recorded.append(("initgroups", name, gid))
    )
    monkeypatch.setattr(os, "setgroups", lambda groups: recorded.append(("setgroups", groups)))
    monkeypatch.setattr(os, "setgid", lambda gid: recorded.append(("setgid", gid)))
    monkeypatch.setattr(os, "setuid", lambda uid: recorded.append(("setuid", uid)))
    return recorded


def _data_dirs(monkeypatch, tmp_path, *, state_exists=True):
    state = tmp_path / "state"
    buckets = tmp_path / "buckets"
    buckets.mkdir()
    if state_exists:
        state.mkdir()
    monkeypatch.setattr(privileges, "get_state_dir", lambda: str(state))
    monkeypatch.setattr(privileges, "get_buckets_path", lambda: str(buckets))
    return state, buckets


def test_a_non_root_run_keeps_its_identity(monkeypatch, tmp_path, calls):
    _data_dirs(monkeypatch, tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    privileges.drop_root_privileges()
    assert calls == []


def test_root_switches_to_the_owner_of_the_state_directory(monkeypatch, tmp_path, calls):
    state, _ = _data_dirs(monkeypatch, tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    real_stat = os.stat

    def fake_stat(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if os.fspath(path) == str(state):
            return SimpleNamespace(st_uid=990, st_gid=980, st_mode=result.st_mode)
        return result

    monkeypatch.setattr(os, "stat", fake_stat)
    import pwd

    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_name="_hsync-server"))
    privileges.drop_root_privileges()
    assert calls == [("initgroups", "_hsync-server", 980), ("setgid", 980), ("setuid", 990)]


def test_an_unknown_owner_drops_supplementary_groups(monkeypatch, tmp_path, calls):
    state, _ = _data_dirs(monkeypatch, tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(privileges, "_data_owner", lambda: (990, 980))
    import pwd

    def missing(uid):
        raise KeyError(uid)

    monkeypatch.setattr(pwd, "getpwuid", missing)
    privileges.drop_root_privileges()
    assert calls == [("setgroups", []), ("setgid", 980), ("setuid", 990)]


def test_root_owned_data_keeps_running_as_root(monkeypatch, tmp_path, calls):
    _data_dirs(monkeypatch, tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(privileges, "_data_owner", lambda: (0, 0))
    privileges.drop_root_privileges()
    assert calls == []


def test_the_buckets_directory_decides_before_the_state_exists(monkeypatch, tmp_path):
    _, buckets = _data_dirs(monkeypatch, tmp_path, state_exists=False)
    st = buckets.stat()
    assert privileges._data_owner() == (st.st_uid, st.st_gid)

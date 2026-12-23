# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""The settings catalogue and the file the console stores its changes in."""

from __future__ import annotations

import json

from hsync_server.config import Settings
from hsync_server.settings_overrides import (
    BYTE_SIZES,
    CATALOGUE,
    read_overrides,
    write_overrides,
)


def test_the_catalogue_covers_every_setting():
    assert set(CATALOGUE) == set(Settings.model_fields)


def test_byte_sizes_are_integer_settings():
    assert all(Settings.model_fields[name].annotation is int for name in BYTE_SIZES)


def test_critical_settings_are_fixed():
    for name in (
        "admin_key",
        "admin_allowed_networks",
        "trusted_proxies",
        "host",
        "port",
        "buckets",
        "state_dir",
        "ssl_enabled",
        "ssl_certfile",
        "ssl_keyfile",
        "ssl_cert_dir",
        "webui_enabled",
    ):
        assert not CATALOGUE[name].editable, name


def test_write_replaces_the_file_and_empty_removes_it(tmp_path):
    path = tmp_path / "state" / "settings.json"
    write_overrides(path, {"HSYNC_B": 2, "HSYNC_A": "x"})
    assert read_overrides(path) == {"HSYNC_A": "x", "HSYNC_B": 2}
    assert list(json.loads(path.read_text())) == ["HSYNC_A", "HSYNC_B"]
    assert [p.name for p in path.parent.iterdir()] == ["settings.json"]
    write_overrides(path, {})
    assert not path.exists()


def test_a_file_that_is_not_an_object_reads_as_empty(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("[1, 2]")
    assert read_overrides(path) == {}
    assert read_overrides(tmp_path / "missing.json") == {}

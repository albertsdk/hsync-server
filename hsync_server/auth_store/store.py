# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""AuthStore composition and the process-wide store cache/registry."""

from __future__ import annotations

from hsync_common.models.store_registry import PerKeyStores

from hsync_server.config import get_auth_db_path

from .accounts import AccountsMixin
from .audit import AuditMixin
from .buckets import BucketsMixin
from .db import DbMixin
from .membership import MembershipMixin

__all__ = ["AuthStore", "get_auth_store", "reset_auth_cache"]


class AuthStore(DbMixin, AccountsMixin, MembershipMixin, BucketsMixin, AuditMixin):
    """Account and membership store on ``state DB``.

    All mutations run inside ``BEGIN IMMEDIATE`` transactions.  The operations are grouped by responsibility into
    mixins (db / accounts / membership / buckets / audit); this class only composes
    them onto one connection-bearing instance.
    """


_registry: PerKeyStores[AuthStore] = PerKeyStores()


def get_auth_store() -> AuthStore:
    """Return the cached :class:`AuthStore` for the global auth DB."""
    path = get_auth_db_path()
    return _registry.get_or_create(path, lambda: AuthStore(path))


def reset_auth_cache() -> None:
    """Drop the cached store, and with it its reference to the auth DB connection."""
    _registry.clear()

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Server-only account and membership store backed by ``state DB``.

This package is the single DRY path for REST, WS, CLI and the built-in
admin bootstrap.  The implementation is split by responsibility:

* ``credentials`` — id/secret minting, token parsing, secret hashing (pure)
* ``models`` — ``AccountRow``/``MemberRow`` and ``TargetNotFoundError``
* ``db`` — SQLite connection, schema and transactions (``DbMixin``)
* ``accounts`` — account lifecycle (``AccountsMixin``)
* ``membership`` — membership/ownership (``MembershipMixin``)
* ``buckets`` — bucket inventory and deletion (``BucketsMixin``)
* ``audit`` — administrative audit trail (``AuditMixin``)
* ``store`` — the composed ``AuthStore`` and its process-wide cache

Every public name is re-exported here, so ``from hsync_server.auth_store
import <name>`` is the single import path.

Consumers: ``hsync_server.auth`` (verify + AuthContext), ``hsync_server.api``
(buckets, admin, members, events), ``hsync_server.__main__`` (CLI admin),
``hsync_server.main`` (lifespan bootstrap).
"""

from hsync_server.exceptions import ConflictError, ForbiddenError

from .accounts import AccountsMixin
from .audit import AUDIT_MAX_ROWS, AuditMixin, AuditRecord
from .buckets import BucketsMixin, _iter_bucket_dirs
from .credentials import (
    ACCOUNT_ID_ALPHABET,
    ACCOUNT_ID_LEN,
    BUILTIN_ADMIN_ID,
    BUILTIN_ADMIN_NAME,
    KEY_PREFIX_LEN,
    LAST_USED_THROTTLE,
    MAX_VALID_DAYS,
    SECRET_HEX_LEN,
    TOKEN_PREFIX,
    _hash_secret,
    _key_prefix,
    _verify_secret,
    check_grace,
    mint_account_id,
    mint_secret,
    parse_expiry,
    parse_token,
    validate_name,
)
from .db import DbMixin
from .membership import MembershipMixin
from .models import AccountRow, MemberRow, TargetNotFoundError
from .store import AuthStore, get_auth_store, reset_auth_cache

__all__ = [
    "ACCOUNT_ID_ALPHABET",
    "ACCOUNT_ID_LEN",
    "AUDIT_MAX_ROWS",
    "BUILTIN_ADMIN_ID",
    "BUILTIN_ADMIN_NAME",
    "KEY_PREFIX_LEN",
    "LAST_USED_THROTTLE",
    "MAX_VALID_DAYS",
    "SECRET_HEX_LEN",
    "TOKEN_PREFIX",
    "AccountRow",
    "AccountsMixin",
    "AuditMixin",
    "AuditRecord",
    "AuthStore",
    "BucketsMixin",
    "ConflictError",
    "DbMixin",
    "ForbiddenError",
    "MemberRow",
    "MembershipMixin",
    "TargetNotFoundError",
    "_hash_secret",
    "_iter_bucket_dirs",
    "_key_prefix",
    "_verify_secret",
    "check_grace",
    "get_auth_store",
    "mint_account_id",
    "mint_secret",
    "parse_expiry",
    "parse_token",
    "reset_auth_cache",
    "validate_name",
]

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Account-secret primitives: id/secret minting, token parsing, secret hashing.

Pure, stateless helpers shared by the store mixins. Nothing here touches the
database.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from datetime import datetime

from hsync_common.ids import mint_cid
from hsync_common.time_utils import SECONDS_PER_DAY

from hsync_server.constants import ACCOUNT_ID_ALPHABET, ACCOUNT_ID_LEN

__all__ = [
    "ACCOUNT_ID_ALPHABET",
    "ACCOUNT_ID_LEN",
    "BUILTIN_ADMIN_ID",
    "BUILTIN_ADMIN_NAME",
    "KEY_PREFIX_LEN",
    "LAST_USED_THROTTLE",
    "MAX_VALID_DAYS",
    "SECRET_HEX_LEN",
    "TOKEN_PREFIX",
    "check_grace",
    "mint_account_id",
    "mint_secret",
    "parse_expiry",
    "parse_token",
    "validate_name",
]

TOKEN_PREFIX = "hs_"
SECRET_HEX_LEN = 64  # secrets.token_hex(32)
KEY_PREFIX_LEN = 8  # first 8 hex chars of the active secret

# Precompiled account-id pattern derived from the SSOT alphabet: one C-level
# fullmatch replaces the 21-iteration Python generator that parse_token ran on
# the per-request auth hot path.
_ACCOUNT_ID_RE = re.compile(f"^[{re.escape(ACCOUNT_ID_ALPHABET)}]{{{ACCOUNT_ID_LEN}}}$")

# Built-in administrator: created when the store is empty, and the owner of every
# bucket the local CLI creates. The id is one of the ordinary ACCOUNT_ID_LEN
# alphanumeric ids, reserved here so it is never minted for another account; the
# name is what the CLI and the REST/CLI surfaces refer to.
BUILTIN_ADMIN_ID = "HsyncAdminBuiltinId01"
BUILTIN_ADMIN_NAME = "admin"

# Longest key validity in days (a century). Unbounded, the expiry leaves the range
# of dates a browser can show, then the range of an SQLite integer.
MAX_VALID_DAYS = 36_500

# Name validation
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SECRET_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

# last_used_at throttle window (seconds)
LAST_USED_THROTTLE = 300  # seconds (5 minutes)


def mint_account_id() -> str:
    """Generate a 21-char alphanumeric account id (same style as ``get_server_cid``).

    ``BUILTIN_ADMIN_ID`` is reserved for the built-in administrator and is never
    minted here.
    """
    while True:
        cid = mint_cid()
        if cid != BUILTIN_ADMIN_ID:
            return cid


def mint_secret() -> str:
    """Generate a 64-char lowercase hex secret (``secrets.token_hex(32)``)."""
    return secrets.token_hex(32)


def parse_token(token: str) -> tuple[str, str] | None:
    """Parse ``hs_<account_id>_<secret 64 hex>`` → ``(id, secret)``.

    Account ids are exactly ``ACCOUNT_ID_LEN`` alphanumeric characters, the
    built-in administrator included. Returns ``None`` if the format is invalid.
    """
    if not token.startswith(TOKEN_PREFIX):
        return None
    rest = token.removeprefix(TOKEN_PREFIX)
    sep = rest.find("_")
    if sep != ACCOUNT_ID_LEN:
        return None
    account_id = rest[:sep]
    secret = rest[sep + 1 :]
    if len(secret) != SECRET_HEX_LEN:
        return None
    if not _ACCOUNT_ID_RE.fullmatch(account_id):
        return None
    # Length is already validated above (== SECRET_HEX_LEN), so the precompiled
    # {64} pattern is equivalent to the ad-hoc `[0-9a-f]+` fullmatch compiled
    # here on every request.
    if not _SECRET_HEX_RE.fullmatch(secret):
        return None
    return account_id, secret


def _hash_secret(secret: str) -> str:
    """Return the stored form of *secret*: its SHA-256, lowercase hex.

    The secret is 256 bits from ``secrets.token_hex`` (:func:`mint_secret`), so
    a fast hash already makes recovering it from a leaked database infeasible;
    a slow password KDF would only add per-request cost and a memory-exhaustion
    surface for unauthenticated callers.
    """
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _verify_secret(secret: str, key_hash: str) -> bool:
    """Whether *secret* hashes to *key_hash* (constant-time comparison)."""
    return hmac.compare_digest(_hash_secret(secret).encode("ascii"), key_hash.encode("ascii"))


def _key_prefix(secret: str) -> str:
    """First ``KEY_PREFIX_LEN`` hex chars of the secret (for logs/audit)."""
    return secret[:KEY_PREFIX_LEN]


def validate_name(name: str) -> str:
    """Validate and return a normalised account name."""
    if not _NAME_RE.fullmatch(name):
        raise ValueError(
            f"Invalid account name '{name}': 1-64 chars, "
            "alphanumeric with . _ - (not starting with . _ -)."
        )
    return name


def check_grace(grace_seconds: int | None) -> int | None:
    """Return *grace_seconds*, refusing one longer than a key may be valid for.

    Consumers: ``hsync_server.api.admin`` (REST), ``hsync_server.cli.accounts`` (CLI).
    """
    limit = MAX_VALID_DAYS * SECONDS_PER_DAY
    if grace_seconds is not None and grace_seconds > limit:
        raise ValueError(f"The grace period must be at most {limit} seconds.")
    return grace_seconds


def parse_expiry(expires_at: str | None, valid_days: int | None) -> int | None:
    """Convert ``expires_at`` (RFC3339 UTC) or ``valid_days`` to a Unix UTC timestamp.

    Raises ``ValueError`` when both are given, or when ``expires_at`` is not a
    valid timezone-aware timestamp in the future: a key issued already expired
    is a disabled account in disguise, which the last-admin guard would not
    see. ``valid_days`` past :data:`MAX_VALID_DAYS` is refused as well. Returns
    ``None`` when neither is given.

    Consumers: ``hsync_server.api.admin`` (REST), ``hsync_server.__main__`` (CLI).
    """
    if expires_at is not None and valid_days is not None:
        raise ValueError("Provide at most one of 'expires_at' or 'valid_days'.")
    if expires_at is not None:
        try:
            dt = datetime.fromisoformat(expires_at)
        except (ValueError, TypeError) as e:
            raise ValueError(f"Invalid expires_at: {e}") from None
        if dt.tzinfo is None:
            raise ValueError("Timestamp must include timezone (UTC).")
        moment = int(dt.timestamp())
        if moment <= int(time.time()):
            raise ValueError("expires_at must be in the future.")
        return moment
    if valid_days is not None:
        if valid_days > MAX_VALID_DAYS:
            raise ValueError(f"valid_days must be at most {MAX_VALID_DAYS}.")
        return int(time.time()) + valid_days * SECONDS_PER_DAY
    return None

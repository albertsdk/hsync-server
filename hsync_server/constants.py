# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Constants for HSYNC Server.

This module contains all magic numbers and constant values used
throughout the application, making them easy to find and modify.
"""

# =============================================================================
# Application Info
# =============================================================================
# Re-export shared constants from hsync-common
from hsync_common.constants import (  # noqa: F401
    CONTENT_TYPE_OCTET_STREAM,
    HEADER_CLIENT_NAME,
    HEADER_CLIENT_VERSION,
    HEADER_PROTOCOL_VERSION,
    HEADER_SERVER_VERSION,
    HSYNC_VERSION,
    HSYNCKEEP_FILENAME,
    is_valid_client_name,
)
from hsync_common.ids import CID_ALPHABET, CID_LENGTH
from hsync_common.labels import ActionLabel  # noqa: F401
from hsync_common.protocol.handshake import PROTOCOL_VERSION_REST  # noqa: F401

# =============================================================================
# Packaged Installation
# =============================================================================

# Conffile shipped by the .deb/.rpm and injected by the systemd unit as
# EnvironmentFile. The frozen binary loads it itself, so a manual start and the
# ``admin`` CLI resolve the packaged data paths exactly like the service does.
SYSTEM_CONFIG_FILE = "/etc/hsync-server/hsync-server.conf"


# =============================================================================
# Network Defaults
# =============================================================================

# Loopback by default (the PostgreSQL/MongoDB/Redis posture): exposing the API
# on a routable interface is an explicit operator decision, taken with
# ``HSYNC_HOST``/``--host`` and, for cleartext, ``HSYNC_ALLOW_PLAINTEXT``.
DEFAULT_BIND_ADDRESS = "127.0.0.1"


# =============================================================================
# File Defaults
# =============================================================================

# Default file permissions for uploaded files (octal)
DEFAULT_FILE_PERMISSIONS = "664"

# Transient backup-file suffix: an in-place upload first copies the existing
# file to ``<name>.backup.part.part`` so readers keep seeing the complete
# original. The snapshot is served, listed-out and deleted by name, so no wire
# path may produce it: a name ending in ``.part`` is refused from every peer
# (``is_internal_name``), and the doubled ``.part`` keeps it apart from the
# resumable ``.part`` of any legal name (that name would itself end in ``.part``).
# A user file ``<name>.backup`` is therefore ordinary content.
BACKUP_SUFFIX = ".backup.part.part"

# Prefix of the in-flight upload temp beside its destination (dot-prefixed, so
# never listed). The temp also carries the reserved ``.part`` suffix, a name no
# client can upload, so the storage quota can skip staging by name without
# letting a tenant hide real files behind it.
UPLOAD_TEMP_PREFIX = ".hsync-upload-"


# =============================================================================
# Alphanumeric IDs
# =============================================================================

# Canonical alphanumeric id alphabet and length — the same shape as the wire CID
# ([A-Za-z0-9], CID_LENGTH chars). Alphabet, length and mint are the
# ``hsync_common.ids`` SSOT, so the server account id and the client CID cannot
# diverge.
ACCOUNT_ID_ALPHABET = CID_ALPHABET
ACCOUNT_ID_LEN = CID_LENGTH


# =============================================================================
# HTTP Headers
# =============================================================================

# Custom headers (values re-exported from hsync_common.constants, the SSOT):
# HEADER_CLIENT_NAME / HEADER_CLIENT_VERSION / HEADER_SERVER_VERSION.
# HEADER_PROTOCOL_VERSION carries the wire-protocol version (single source of
# truth in hsync_common.protocol). Unlike the app version, a mismatch here is
# a hard failure (no legacy support).


# =============================================================================
# Content Types
# =============================================================================

# CONTENT_TYPE_OCTET_STREAM is re-exported from hsync_common.constants above
# (SSOT shared with hsync-client and mirrored by hsync-android).


# =============================================================================
# WebSocket Messages
# =============================================================================

# Authentication message types
WS_MSG_TYPE_AUTH = "auth"


# =============================================================================
# Delta staging
# =============================================================================

# Slab between free-space re-checks while a delta literal (or its decompressed
# copy) is written. statvfs already reflects the bytes on disk, so reserving the
# next slab keeps the operator reserve intact; the overshoot is bounded by one
# slab. Shared by the literal writer and the server decompressor.
STAGING_SPACE_CHECK_BYTES = 8 * 1024 * 1024

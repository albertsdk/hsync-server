# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
File operations API subpackage.

This module provides REST API endpoints for file management:
- File upload with integrity verification (SHA-256)
- File download with streaming response
- File listing with sorting options
- File deletion with event broadcasting
"""

from hsync_server.api.files.delete import delete_file
from hsync_server.api.files.delta import (
    delta_apply,
    get_delta_data,
    get_delta_signatures,
    post_delta_signatures,
)
from hsync_server.api.files.download import download_file
from hsync_server.api.files.list import (
    get_dirs,
    get_files,
    get_tombstones,
    get_upload_status,
    post_tombstones,
)
from hsync_server.api.files.permissions import (
    apply_metadata_to_existing_file,
    patch_file_permissions,
)
from hsync_server.api.files.rename import rename_file
from hsync_server.api.files.streams import (
    commit_stream,
    discard_stream,
    get_stream,
    open_stream,
    read_stream_blocks,
    read_stream_manifest,
    write_stream_blocks,
)
from hsync_server.api.files.symlinks import create_symlink
from hsync_server.api.files.upload import upload_file

__all__ = [
    "apply_metadata_to_existing_file",
    "commit_stream",
    "create_symlink",
    "delete_file",
    "delta_apply",
    "discard_stream",
    "download_file",
    "get_delta_data",
    "get_delta_signatures",
    "get_dirs",
    "get_files",
    "get_stream",
    "get_tombstones",
    "get_upload_status",
    "open_stream",
    "patch_file_permissions",
    "post_delta_signatures",
    "post_tombstones",
    "read_stream_blocks",
    "read_stream_manifest",
    "rename_file",
    "upload_file",
    "write_stream_blocks",
]

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Custom exceptions for HSYNC Server.

This module defines a hierarchy of exceptions for better error handling
and more informative error responses. Each exception includes an error
code for debugging and monitoring purposes.

Error Code Format: HSYNC-XXXX
- 1XXX: Validation errors
- 2XXX: Resource not found errors
- 3XXX: Authentication/Authorization errors
- 4XXX: File operation errors
- 5XXX: Internal server errors
"""

from typing import Any

from hsync_common.exceptions import HSyncError as _CommonHSyncError


class HSyncError(_CommonHSyncError):
    """
    Base exception for all HSYNC server errors.

    Inherits the common construction contract (``message``, ``error_code``,
    ``details``, ``to_dict()``) from ``hsync_common.exceptions.HSyncError``
    and keeps the server-specific default error code (``HSYNC-5000``).
    """

    error_code: str = "HSYNC-5000"
    default_message: str = "An unexpected error occurred"


# =============================================================================
# Validation Errors (1XXX)
# =============================================================================


class ValidationError(HSyncError):
    """Invalid input data provided."""

    error_code = "HSYNC-1000"
    default_message = "Validation error"


class InvalidBucketNameError(ValidationError):
    """Bucket name contains invalid characters."""

    error_code = "HSYNC-1001"
    default_message = "Invalid bucket name"


class InvalidPathError(ValidationError):
    """File path is invalid or contains path traversal."""

    error_code = "HSYNC-1002"
    default_message = "Invalid path"


class InvalidPermissionFormatError(ValidationError):
    """Permission format is invalid."""

    error_code = "HSYNC-1003"
    default_message = "Invalid permission format"


class ChecksumMismatchError(ValidationError):
    """SHA-256 checksum verification failed."""

    error_code = "HSYNC-1005"
    default_message = "Checksum mismatch"


class FileTooLargeError(ValidationError):
    """File exceeds maximum allowed size."""

    error_code = "HSYNC-1006"
    default_message = "File too large"


class InvalidFilenameError(ValidationError):
    """Filename contains invalid characters or is reserved."""

    error_code = "HSYNC-1007"
    default_message = "Invalid filename"


# =============================================================================
# Resource Not Found Errors (2XXX)
# =============================================================================


class ResourceNotFoundError(HSyncError):
    """Requested resource does not exist."""

    error_code = "HSYNC-2000"
    default_message = "Resource not found"


class BucketNotFoundError(ResourceNotFoundError):
    """Bucket does not exist."""

    error_code = "HSYNC-2001"
    default_message = "Bucket not found"


class FileNotFoundError(ResourceNotFoundError):
    """File does not exist."""

    error_code = "HSYNC-2002"
    default_message = "File not found"


# =============================================================================
# Authentication/Authorization Errors (3XXX)
# =============================================================================


class AuthenticationError(HSyncError):
    """Authentication failed."""

    error_code = "HSYNC-3000"
    default_message = "Authentication failed"


class InvalidApiKeyError(AuthenticationError):
    """API key is invalid or missing."""

    error_code = "HSYNC-3001"
    default_message = "Invalid API key"


class MissingApiKeyError(AuthenticationError):
    """API key was not provided."""

    error_code = "HSYNC-3002"
    default_message = "API key required"


class ForbiddenError(HSyncError):
    """The caller is authenticated but lacks permission."""

    error_code = "HSYNC-3003"
    default_message = "Forbidden"


class ConflictError(HSyncError):
    """The operation conflicts with existing state.

    *reason* is a stable slug put in ``details["reason"]``: the web console
    translates the refusal from it, the English message stays for the CLI.
    """

    error_code = "HSYNC-3004"
    default_message = "Conflict"

    def __init__(
        self,
        message: str | None = None,
        details: dict[str, Any] | None = None,
        *,
        reason: str | None = None,
    ) -> None:
        super().__init__(message, {**(details or {}), **({"reason": reason} if reason else {})})

    @property
    def reason(self) -> str | None:
        """The refusal's slug, when the raiser gave one."""
        return self.details.get("reason")


class BucketQuotaExceededError(HSyncError):
    """The account already owns the maximum number of buckets.

    Consumers: ``hsync_server.bucket_provisioning.create_bucket`` raises it on
    the self-service paths (``POST /buckets`` and the upload auto-create);
    ``hsync_server.api.buckets`` translates it to the documented 403 body.
    The admin CLI and the admin create-on-behalf endpoint bypass the quota.
    """

    error_code = "HSYNC-3005"
    default_message = "Bucket quota exceeded for account"


class StorageQuotaExceededError(HSyncError):
    """The write would push the bucket owner past ``HSYNC_MAX_STORAGE_PER_ACCOUNT``.

    Consumers: ``hsync_server.storage_quota.enforce_storage_quota`` (upload and
    delta apply). 403 like the bucket quota: retrying cannot succeed until the
    owner frees space or the operator raises the quota.
    """

    error_code = "HSYNC-3006"
    default_message = "Storage quota exceeded for the bucket owner"


# =============================================================================
# File Operation Errors (4XXX)
# =============================================================================


class FileOperationError(HSyncError):
    """File operation failed."""

    error_code = "HSYNC-4000"
    default_message = "File operation failed"


class UploadError(FileOperationError):
    """File upload failed."""

    error_code = "HSYNC-4001"
    default_message = "Upload failed"


class DeleteError(FileOperationError):
    """File deletion failed."""

    error_code = "HSYNC-4003"
    default_message = "Delete failed"


class InsufficientStorageError(FileOperationError):
    """Insufficient storage space on server."""

    error_code = "HSYNC-4004"
    default_message = "Insufficient storage space"


class _TokenResolutionMixin(HSyncError):
    """Mixin injecting the causal contract ``resolution`` token into ``to_dict``.

    Shared by the upload-outcome exceptions that carry an explicit machine-
    readable token (ADR-0022 §4.6). Inherits :class:`HSyncError` so
    ``super().to_dict()`` resolves statically for the type checker.
    """

    token: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize with the explicit contract token (ADR-0022 §4.6)."""
        payload = super().to_dict()
        payload["resolution"] = self.token
        return payload


class SupersededError(_TokenResolutionMixin, FileOperationError):
    """Upload is causally dominated by the stored version (stale/ancestor).

    No conflicted copy is created: the incoming content is fully contained in
    the winner's history, so nothing is lost. The client should download the
    current version instead.
    """

    error_code = "HSYNC-4005"
    default_message = "Upload superseded by a newer version"
    # Machine-readable outcome token of the causal upload contract (ADR-0022
    # §4.6), matching the token the LAN master returns so uploaders can branch
    # on the outcome regardless of the transport.
    token = "superseded"


class ConflictLostError(_TokenResolutionMixin, FileOperationError):
    """Upload lost a causal tie-break (true divergence).

    The incoming bytes are preserved on the receiver as a conflicted copy; the
    client should download the winning version.
    """

    error_code = "HSYNC-4006"
    default_message = "Upload lost a conflict tie-break; content preserved as conflicted copy"
    # Machine-readable outcome token (ADR-0022 §4.6), matching the LAN master.
    token = "conflict_lost"


# =============================================================================
# Admission Errors (1XXX transport)
# =============================================================================


class _RetryableAdmissionError(HSyncError):
    """An admission refusal the caller should retry after ``retry_after_s`` seconds.

    The REST handler and the pre-body gate turn ``retry_after_s`` into a
    ``Retry-After`` header; the WebSocket handshake closes with 1013.
    """

    def __init__(self, retry_after_s: int = 1, message: str | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = max(1, retry_after_s)


class AuthRateLimitedError(_RetryableAdmissionError):
    """The client network exhausted its budget of failed token verifications.

    Raised by ``hsync_server.auth.verify_token`` before verifying, from
    ``hsync_server.rate_limiter.auth_attempt_limiter``.
    """

    error_code = "HSYNC-1011"
    default_message = "Too many authentication attempts"


class BucketProbeLimitedError(_RetryableAdmissionError):
    """The account spent its budget of refused bucket names.

    A bucket name is global, so creating one tells the caller whether another
    account holds it; every other route answers 404 for both cases. Each name
    refused because it belongs to someone else is charged, and past the budget
    every creation from the account is refused (a free name included), so the
    answer no longer says which names exist. Raised by
    ``hsync_server.api.authz.refuse_bucket_probe`` from
    ``hsync_server.rate_limiter.bucket_probe_limiter``.
    """

    error_code = "HSYNC-1012"
    default_message = "Too many unavailable bucket names"


class TransferSessionLimitError(_RetryableAdmissionError):
    """The account or the bucket holds too many open transfer sessions (ADR-0070)."""

    error_code = "HSYNC-1013"
    default_message = "Too many open transfer sessions"


class TransferSessionBusyError(_RetryableAdmissionError):
    """Another request is still using the transfer session (ADR-0070)."""

    error_code = "HSYNC-1014"
    default_message = "The transfer session is in use"


class EarlyReadLimitError(_RetryableAdmissionError):
    """Too many devices copy uncommitted blocks at the same time (ADR-0071)."""

    error_code = "HSYNC-1015"
    default_message = "Too many early reads"

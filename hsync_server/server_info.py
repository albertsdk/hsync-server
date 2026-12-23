# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""
Runtime facts of the serving process, for the admin overview.

The certificate is recorded when ``__main__`` binds it, because the served one
is what clients pin: the file on disk may already hold a rotated identity that
only the next restart serves.

Consumers: ``hsync_server.__main__`` (records the served certificate),
``hsync_server.main`` (records the start), ``hsync_server.api.admin_server``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from hsync_common.ssl_utils import compute_cert_fingerprint

__all__ = [
    "CertificateSummary",
    "mark_started",
    "read_certificate_summary",
    "served_certificate",
    "set_served_certificate",
    "started_at",
]


@dataclass(frozen=True)
class CertificateSummary:
    """What an operator checks about a certificate: its pin and its expiry."""

    fingerprint: str
    not_valid_after: int


def read_certificate_summary(path: str | Path) -> CertificateSummary | None:
    """Summarize the PEM certificate at *path*, or ``None`` if it cannot be read."""
    try:
        cert = x509.load_pem_x509_certificate(Path(path).read_bytes())
    except (OSError, ValueError):
        return None
    return CertificateSummary(
        fingerprint=f"sha256:{compute_cert_fingerprint(cert)}",
        not_valid_after=int(cert.not_valid_after_utc.timestamp()),
    )


_started_at: float | None = None
_served_certificate: CertificateSummary | None = None


def mark_started() -> None:
    global _started_at
    _started_at = time.time()


def started_at() -> float | None:
    return _started_at


def set_served_certificate(summary: CertificateSummary | None) -> None:
    global _served_certificate
    _served_certificate = summary


def served_certificate() -> CertificateSummary | None:
    return _served_certificate

# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""``hsync-server admin tls``: inspect and rotate the served certificate."""

from __future__ import annotations

import json
import ssl
from pathlib import Path
from typing import Annotated

import typer

from hsync_server.cli.common import _fail

tls_app = typer.Typer(name="tls", help="Inspect the server TLS certificate.")


def _server_identity_paths() -> tuple[Path, Path]:
    """Resolve the (certificate, private key) paths the server serves TLS with.

    Prefers explicit ``--ssl-certfile``/``--ssl-keyfile`` (``HSYNC_SSL_CERTFILE``
    / ``HSYNC_SSL_KEYFILE``); otherwise the auto-generated ``server.crt`` /
    ``server.key`` inside ``HSYNC_SSL_CERT_DIR``.
    """
    from hsync_server.config import get_ssl_cert_dir, get_ssl_certfile, get_ssl_keyfile

    cert = get_ssl_certfile()
    key = get_ssl_keyfile()
    if cert and key:
        return Path(cert), Path(key)
    cert_dir = Path(get_ssl_cert_dir())
    return cert_dir / "server.crt", cert_dir / "server.key"


def _server_certificate_path() -> Path | None:
    """Resolve the certificate the server serves TLS with, or None."""
    return _server_identity_paths()[0]


@tls_app.command("fingerprint")
def tls_fingerprint(
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Print the server certificate's SHA-256 fingerprint for out-of-band verification.

    This reads the **persisted certificate file**. A running server keeps serving
    the certificate it loaded at startup until it is restarted, so this is not a
    "served" check: after rotating, restart the service and verify what clients
    actually see with ``hsync trust server fingerprint <host>``. The fingerprint
    is stable across restarts (the certificate is persisted), so it is safe to
    distribute out of band.
    """
    from hsync_common.ssl_utils import fingerprint_from_der

    from hsync_server.config import get_ssl_enabled

    if not get_ssl_enabled():
        _fail("server TLS is disabled; there is no certificate to inspect.")
    cert_path = _server_certificate_path()
    if cert_path is None or not cert_path.is_file():
        _fail(f"certificate not found at {cert_path}; start the server once to generate it.")
    try:
        der = ssl.PEM_cert_to_DER_cert(cert_path.read_text(encoding="ascii"))
    except (OSError, ValueError) as exc:
        _fail(f"cannot read certificate {cert_path}: {exc}")
    fingerprint = f"sha256:{fingerprint_from_der(der)}"
    if as_json:
        typer.echo(json.dumps({"fingerprint": fingerprint, "certificate": str(cert_path)}))
    else:
        typer.echo(fingerprint)


@tls_app.command("rotate")
def tls_rotate(
    hostname: Annotated[
        str | None,
        typer.Option("--hostname", help="Certificate common name (default: system hostname)."),
    ] = None,
) -> None:
    """Regenerate the server TLS certificate and key, and print the new fingerprint.

    The certificate is self-signed and validated by fingerprint pinning. The
    running server keeps serving the **previously loaded** certificate until it
    is restarted (uvicorn reads ``ssl_certfile`` once at bind), so after rotating:

    1. give clients both the old and the new fingerprint (rotation window);
    2. restart the service;
    3. verify the **served** certificate from a client
       (``hsync trust server fingerprint <host>``), not the file.
    """
    from hsync_common.ssl_utils import (
        compute_cert_fingerprint,
        load_pem_certificate_and_key,
        verify_keypair_matches,
    )

    from hsync_server.config import get_ssl_certfile, get_ssl_enabled, get_ssl_keyfile
    from hsync_server.ssl_utils import generate_self_signed_cert

    if not get_ssl_enabled():
        _fail("server TLS is disabled; there is no certificate to rotate.")
    if get_ssl_certfile() and get_ssl_keyfile():
        _fail(
            "the certificate is provided explicitly "
            "(HSYNC_SSL_CERTFILE/HSYNC_SSL_KEYFILE); rotate it outside HSYNC."
        )
    cert_path, key_path = _server_identity_paths()
    generate_self_signed_cert(str(cert_path), str(key_path), hostname=hostname)
    # Re-read what was written: a half-completed rotation (key without its
    # certificate, or a mismatched pair) must fail here instead of being announced
    # with a fingerprint the server cannot serve.
    try:
        certificate, private_key = load_pem_certificate_and_key(cert_path, key_path)
        verify_keypair_matches(certificate, private_key, who="server TLS certificate")
    except (OSError, ValueError) as exc:
        _fail(f"rotated certificate failed verification: {exc}")
    fingerprint = compute_cert_fingerprint(certificate)
    typer.echo(f"Certificate rotated: {cert_path}")
    typer.echo(f"New fingerprint: sha256:{fingerprint}")
    typer.echo(
        "Restart the service to serve the new certificate, then verify it from a client "
        "with 'hsync trust server fingerprint <host>'.",
        err=True,
    )

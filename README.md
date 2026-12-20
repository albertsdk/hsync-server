<p align="center">
  <img src="docs/assets/hsync-server-social-preview.png" alt="HSYNC Server — Your own real-time sync hub. A central copy as plain directories, accounts and roles, real-time events. Docker, Debian/Ubuntu, RHEL, Raspberry Pi. Example commands: start the server over HTTPS, add an account, create and share a bucket, print the TLS fingerprint.">
</p>

<p align="center">
  <a href="docs/getting-started.md">Install</a> ·
  <a href="docs/deployment.md">Deploy on the Internet</a> ·
  <a href="docs/README.md">Documentation</a> ·
  <a href="https://github.com/albertsdk/hsync">HSYNC ecosystem</a>
</p>

<p align="center">
  <a href="https://github.com/albertsdk/hsync-server/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/albertsdk/hsync-server/ci.yml?branch=main&amp;label=CI&amp;logo=github" alt="CI build status"></a>
  <a href="https://codecov.io/gh/albertsdk/hsync-server"><img src="https://codecov.io/gh/albertsdk/hsync-server/graph/badge.svg?branch=main" alt="Test coverage"></a>
  <a href="https://github.com/albertsdk/hsync-server/releases/latest"><img src="https://img.shields.io/github/v/release/albertsdk/hsync-server?sort=semver&amp;label=release" alt="Latest release"></a>
  <a href="https://github.com/albertsdk/hsync-server/pkgs/container/hsync-server"><img src="https://img.shields.io/badge/ghcr.io-hsync--server-2496ED?logo=docker&amp;logoColor=white" alt="Container image on ghcr.io"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/albertsdk/hsync-server?label=license" alt="License: BSD-3-Clause"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/stack-Python_3-3776AB?logo=python&amp;logoColor=white" alt="Technology stack: Python 3"></a>
</p>

---

**HSYNC Server keeps a central copy of your shared folders and tells every
device the moment something changes.** Each shared folder is a **bucket**: a
plain directory on the server. Devices sync with it through the
[HSYNC Client](https://github.com/albertsdk/hsync-client) or
[HSYNC Desktop](https://github.com/albertsdk/hsync-desktop); the server is the
storage and coordination hub, from a NAS on a small LAN to a VPS serving
several offices.

> [!TIP]
> **Do you need a server?** If all your devices share one local network, start
> with the client's [p2p mode](https://github.com/albertsdk/hsync-client/blob/main/docs/p2p-mode.md)
> instead. Run HSYNC Server when you want a central copy, devices that are not
> online together, or many accounts.

## What makes HSYNC Server different

| | Feature | What it means for you |
| --- | --- | --- |
| 🔄 | **Real-time by default** | Connected clients receive a WebSocket event as soon as a bucket changes, instead of waiting for a polling interval. |
| 📂 | **Plain storage** | A bucket is a directory: files keep their original format, symbolic links stay links, and your usual backup tools work unchanged. |
| 👥 | **Accounts and roles** | `admin` server-wide, `owner` and `member` per bucket, with per-account tokens you can rotate, expire, or disable. |
| 🕰️ | **Version history** | Overwritten and deleted files are kept as snapshots you can inspect, restore, or prune with `hsync-server admin history`. |
| 🪦 | **No resurrected files** | Deletion tombstones and causal versions stop a device that was offline from bringing a deleted file back. |
| 🚀 | **Efficient transfers** | rsync-style delta transfer, zstd compression, and resumable uploads. |
| 🛡️ | **Guard rails** | SHA-256 verification, upload size limits, per-account storage quotas, and per-IP rate limiting. |
| 🔐 | **HTTPS you control** | Built-in TLS with a certificate clients pin by fingerprint, or TLS at your reverse proxy. The server binds to loopback until you choose to expose it. |
| 📊 | **Observable** | Prometheus metrics and structured logs. No vendor account, no telemetry. |

## Getting started

| I want to… | Guide |
| --- | --- |
| Install with Docker on a host that has Docker | [Installer script](docs/getting-started-script.md) or [Docker / Compose](docs/getting-started-docker.md) |
| Install on Debian / Ubuntu | [Debian package](docs/getting-started-deb.md) |
| Install on Fedora / RHEL / Rocky / Alma | [RPM package](docs/getting-started-rpm.md) |
| Install with `pipx` or `uv` | [PyPI package](docs/getting-started-pypi.md) |
| Run from a clone for development | [From source](docs/getting-started-source.md) |
| Connect the first client | [Getting Started](docs/getting-started.md) |
| Expose the server to the Internet | [Production deployment](docs/deployment.md) |

The [Getting Started](docs/getting-started.md) chooser compares the methods;
[Roles and Permissions](docs/roles-and-permissions.md) covers accounts, roles
and keys.

## Architecture Overview

```mermaid
flowchart TB
    subgraph Clients["👥 Clients"]
        CA["🖥️ Client A<br/><small>Office Desktop</small>"]
        CB["💻 Client B<br/><small>Laptop</small>"]
    end

    subgraph Server["🗄️ HSYNC Server"]
        API["🌐 REST API<br/><small>Upload/Download</small>"]
        WS["📡 WebSocket Hub<br/><small>Real-time Events</small>"]
        BUCKET["📁 Bucket Storage<br/><small>File Repository</small>"]
    end

    CA -->|"① Upload"| API
    CB -->|"① Upload"| API
    API -->|"② Store"| BUCKET
    BUCKET -->|"③ Read"| API
    API -->|"④ Download"| CA
    API -->|"④ Download"| CB
    WS -.->|"⑤ Notify"| CA
    WS -.->|"⑤ Notify"| CB

    style CA fill:#e1f5fe,stroke:#01579b,color:#01579b
    style CB fill:#e1f5fe,stroke:#01579b,color:#01579b
    style API fill:#c8e6c9,stroke:#2e7d32,color:#1b5e20
    style WS fill:#fff3e0,stroke:#e65100,color:#e65100
    style BUCKET fill:#f3e5f5,stroke:#7b1fa2,color:#7b1fa2
```

## Command Line Options

```text
hsync-server [options]
```

| Option | Description | Default |
|--------|-------------|---------|
| `--env-file PATH` | Load environment variables from file | - |
| `--host HOST[:PORT]` | Address to bind (`HOST[:PORT]`, e.g. `0.0.0.0:9753` or `[::1]:9753`; the port is mutually exclusive with `-p/--port`) | `127.0.0.1` (loopback) |
| `-p, --port PORT` | Server port | `9753` |
| `--log-level LEVEL` | Log level (debug, info, warning, error, critical) | `info` |
| `--color MODE` | Colorize log output: `auto` (terminal only, honors `NO_COLOR`), `always`, `never` | `auto` |
| `--ssl` | Enable HTTPS/WSS (auto-generates certs if not provided) | disabled |
| `--ssl-cert FILE` | Path to SSL certificate (PEM format) | auto-generated |
| `--ssl-key FILE` | Path to SSL private key (PEM format) | auto-generated |
| `--ssl-cert-dir DIR` | Directory for auto-generated certificates | `./certs` |
| `-V, --version` | Show version | - |

These are the global options. The `admin` command group (`hsync-server admin …`)
manages accounts, buckets, TLS certificates, and storage maintenance (pruning
conflicted copies, overwrite snapshots and preserved versions) — see
[Roles and Permissions → CLI tools](docs/roles-and-permissions.md#cli-tools).

## Building a Standalone Binary

`./compile.sh` freezes the server into a self-contained executable (no Python
required). Targets, outputs and cross-build notes are in
[From source → Standalone binary](docs/getting-started-source.md#standalone-binary-no-python-on-the-target)
and [Contributing](CONTRIBUTING.md).

## Configuration

The server is configured entirely through `HSYNC_*` environment variables.
See the [Environment Variables table](docs/README.md#environment-variables) in
the documentation for the complete list with defaults and descriptions.

Clients authenticate with per-account tokens (`hs_<id>_<secret>`); see
[Authentication](docs/authentication.md) for the auth flow and the built-in
admin account.

Key variables:

| Variable | Description | Default |
|----------|-------------|---------|
| `HSYNC_ADMIN_KEY` | Built-in admin secret (64 hex chars). If unset, the server generates one and prints the admin account token once at startup | auto-generated |
| `HSYNC_HOST` | Bind address; set `0.0.0.0` to serve the network | `127.0.0.1` |
| `HSYNC_PORT` | Server port | `9753` |
| `HSYNC_LOG_LEVEL` | Log level | `info` |
| `HSYNC_BUCKETS` | Directory for bucket data storage | `<app>/buckets` from source, `./buckets` in a packaged binary (absolute, resolved at startup) |
| `HSYNC_STATE_DIR` | Directory for the per-bucket state DBs and the global auth DB (causal versions, tombstones, accounts) | `<app>/state` from source, `./state` in a packaged binary (absolute, resolved at startup) |
| `HSYNC_MAX_UPLOAD_SIZE` | Maximum upload size in bytes | `10737418240` (10 GiB) |

> **Note**: The server runs as one process per state directory. It uses
> asynchronous I/O (FastAPI + asyncio), so that process serves many clients at
> once. A second server started on the same `HSYNC_STATE_DIR` refuses to start
> (see [Operations → One process per state directory](docs/operations.md#one-process-per-state-directory)).

## Documentation

| Document | What it covers |
| -------- | -------------- |
| [Documentation Index](docs/README.md) | System requirements, env vars, upgrade, client examples |
| [Getting Started](docs/getting-started.md) | Chooser for the install methods and first connection |
| [Roles and Permissions](docs/roles-and-permissions.md) | Accounts, roles, keys, bucket membership and CLI tools |
| [Deployment Guide](docs/deployment.md) | Docker Compose, reverse proxy, systemd, troubleshooting |
| [Reverse Proxy](docs/reverse-proxy.md) | nginx and Traefik reverse-proxy examples |
| [Operations Guide](docs/operations.md) | Backup/restore, upgrade, monitoring, performance |
| [Security Best Practices](docs/security-best-practices.md) | Hardening checklist for Internet-facing servers |
| [API Reference](docs/api.md) | Complete REST + WebSocket API reference |
| [Authentication](docs/authentication.md) | Account tokens, WebSocket handshake, CID registration |
| [Architecture](docs/internal/architecture.md) | Server components and module structure |
| [Sync Flow](docs/sync-flow.md) | Server-side sync flow: storage, events, tombstones |
| [FAQ](docs/faq.md) | Frequently asked questions and troubleshooting |
| [Contributing](CONTRIBUTING.md) | Development setup and contribution guidelines |
| [Contributors](CONTRIBUTORS.md) | People who contribute to HSYNC |
| [Report an issue](https://github.com/albertsdk/hsync-server/issues) | Open development and bug tracking |
| [Security Policy](SECURITY.md) | Supported versions and how to report vulnerabilities |

## Associated Ecosystem Components

The other components of the HSYNC ecosystem:

- [HSYNC Main](https://github.com/albertsdk/hsync/blob/main/README.md) — Umbrella repository and project overview.
- [HSYNC Desktop](https://github.com/albertsdk/hsync-desktop/blob/main/README.md) — Desktop GUI front-end.
- [HSYNC Client](https://github.com/albertsdk/hsync-client/blob/main/README.md) — Reference client agent: the `hsync` CLI and its sync engine.
- [HSYNC Rendezvous](https://github.com/albertsdk/hsync-rendezvous/blob/main/README.md) — Optional Internet rendezvous node for P2P.
- [HSYNC Common](https://github.com/albertsdk/hsync-common/blob/main/README.md) — Shared library: data models, protocol, delta transfer, hashing.
- HSYNC Android — Android client app. *(in development; repository not yet public)*

## Security & Vulnerability Reporting

To report a vulnerability, please use GitHub's **Private Vulnerability Reporting**:

👉 **[Report a vulnerability](https://github.com/albertsdk/hsync-server/security/advisories/new)**

See our [Security Policy](SECURITY.md) for supported versions and hardening
recommendations.

## A note from the maintainer

HSYNC started from a personal need: replicating a folder from a PC or an Android
device to a NAS, mainly for backup. None of the tools I tried met all my
requirements, so I built one, and used it to learn the languages, algorithms,
and frameworks involved along the way. What began as a hobby has grown into a
complete ecosystem under continuous development.

HSYNC is developed in spare time. Please keep that in mind when you open an
issue or a pull request: we are all doing our best to build something useful
together.

## License & disclaimer

Distributed under the [BSD 3-Clause License](LICENSE).

> [!WARNING]
> HSYNC can create, overwrite, move, and delete files. Misconfiguration, software
> defects, or unexpected conditions may result in data loss or corruption. Test
> with non-critical data first and always maintain verified, independent backups.

This disclaimer supplements, and does not replace, the warranty disclaimer and
limitation of liability of the [BSD 3-Clause License](LICENSE): the software is
provided "as is", without warranty of any kind.

# Getting Started — PyPI package

This page installs `hsync-server` from
[PyPI](https://pypi.org/project/hsync-server/) into an isolated Python
environment. Use it when the host already runs Python 3.12–3.14 and you prefer
the standard Python tooling to a container or a distribution package.

> **Another method instead?** See the [Getting Started](getting-started.md)
> chooser.

## Prerequisites

- Linux or macOS with Python 3.12, 3.13 or 3.14
- [`pipx`](https://pipx.pypa.io/) (recommended) or
  [`uv`](https://docs.astral.sh/uv/)

## Install

```bash
pipx install hsync-server
```

With `uv`:

```bash
uv tool install hsync-server
```

## Verify the installation

```bash
hsync-server --version
```

## Start the server

```bash
mkdir -p ~/hsync-data/buckets && cd ~/hsync-data
hsync-server --ssl --host 0.0.0.0 --port 9753
```

The server keeps its data in the directory you start it from: `buckets/` must
exist (otherwise it stops with `buckets directory not found`), `state/` and
`certs/` are created on start. Run the `admin` commands below from the same
directory, or point every run at the same place with `HSYNC_BUCKETS`,
`HSYNC_STATE_DIR` and `HSYNC_SSL_CERT_DIR`. By default the server listens on
`127.0.0.1` with plain HTTP; `--ssl` serves `https://SERVER_IP:9753` with an
auto-generated self-signed certificate, and `--host 0.0.0.0` exposes it to the
network (a cleartext bind on a routable interface is refused).
`hsync-server --help` lists every option and default; `--env-file PATH` loads
settings from a file.

> Exposing the server to the Internet requires the production steps in the
> [Deployment Guide](deployment.md) (reverse proxy, TLS, firewall).

## Create the first account

Accounts and buckets are managed by the same binary:

```bash
hsync-server admin client add --help
hsync-server admin bucket create --help
```

Clients pin the server certificate: print its fingerprint with
`hsync-server admin tls fingerprint` and add it on each client with
`hsync trust server add SERVER_IP:9753 sha256:…`.

The [Roles and Permissions](roles-and-permissions.md) reference lists every
administrative command and the per-installation way to invoke it.

## Manage and update

```bash
pipx upgrade hsync-server
pipx uninstall hsync-server
```

## Next

- **Connect your clients** — each one authenticates with an account token
  (`hs_<id>_<secret>`) in its `HSYNC_API_KEY`; the
  [client Getting Started](https://github.com/albertsdk/hsync-client/blob/main/docs/getting-started.md)
  covers the client side.
- **Operate it** — backup, restore, upgrade and monitoring in the
  [Operations Guide](operations.md).

## Notes

- `pipx` installs and upgrades `hsync-server` together with its matching
  `hsync-common` release.
- To run continuously, keep the process under your own supervisor; the packaged
  systemd unit is shown in the [Debian package guide](getting-started-deb.md).

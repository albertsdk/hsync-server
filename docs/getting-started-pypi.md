# Getting Started — PyPI package

This page installs `hsync-server` from
[PyPI](https://pypi.org/project/hsync-server/) into an isolated Python
environment. Use it when the host already runs Python 3.12–3.14 and you prefer
the standard Python tooling to a container or a distribution package.

> **Another method instead?** The [Getting Started](getting-started.md) chooser
> lists every option: installer script, Docker/Compose, `.deb`, `.rpm` and
> source.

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
hsync-server --port 9753
```

The server answers on `https://SERVER_IP:9753` with a self-signed certificate;
add `--ssl` to enable HTTPS/WSS with auto-generated certificates. Every option
and its default is listed by `hsync-server --help`; set `--env-file PATH` to load
the bundled configuration style from a file.

> Exposing the server to the Internet requires the production steps in the
> [Deployment Guide](deployment.md) (reverse proxy, TLS, firewall).

## Create the first account

Accounts and buckets are managed by the same binary:

```bash
hsync-server admin client add --help
hsync-server admin bucket create --help
```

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

- `hsync-server` depends on the matching `hsync-common` release (the shared
  protocol library), so `pipx` installs and upgrades both together.
- Continuous operation usually runs as a service. When installing from PyPI, keep
  the process under your own supervisor; the packaged systemd unit is shown in
  the [Debian package guide](getting-started-deb.md).

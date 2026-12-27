# Getting Started — Debian/Ubuntu package

The `.deb` installs a frozen server under `/usr/lib/hsync-server` (with
`/usr/bin/hsync-server` on `PATH`), a hardened `hsync-server.service` systemd
unit, a dedicated `_hsync-server` system user, and a conffile at
`/etc/hsync-server/hsync-server.conf`. No Docker and no Python are required.

## Prerequisites

- <img src="assets/os/debian.svg" alt="Debian" width="16" height="16"> <img src="assets/os/ubuntu.svg" alt="Ubuntu" width="16" height="16"> Debian or Ubuntu, `amd64`, `arm64` or `armhf`
- A root shell or `sudo`

## Install

### From the release (recommended)

Download the latest package for your architecture and install it:

```bash
curl -fLO "https://github.com/albertsdk/hsync-server/releases/latest/download/hsync-server-amd64.deb"
sudo dpkg -i hsync-server-amd64.deb
sudo apt install -f
```

The URL points to the **latest stable** release; use `arm64` or `armhf` instead
of `amd64` on those architectures. To pin a version, use
`https://github.com/albertsdk/hsync-server/releases/download/vX.Y.Z/hsync-server_<version>_<arch>.deb`.

### Build from the checkout

Follow the build steps in [Contributing](../CONTRIBUTING.md).
`./compile.sh --target deb-all` cross-builds the `amd64`, `arm64` and `armhf`
packages inside Docker.

## Configure before the first start

The package never enables the service automatically. Edit the conffile as
root: set the built-in admin secret and enable TLS so real clients can
authenticate.

```bash
sudo sh -c 'sed -i \
  "s|^HSYNC_ADMIN_KEY=.*|HSYNC_ADMIN_KEY=$(openssl rand -hex 32)|" \
  /etc/hsync-server/hsync-server.conf'
sudo sed -i \
  's|^#HSYNC_SSL_ENABLED=false|HSYNC_SSL_ENABLED=true|' \
  /etc/hsync-server/hsync-server.conf
```

Data is stored under `/var/lib/hsync-server`; logs under
`/var/log/hsync-server`. The service and a manual `sudo hsync-server` both read
this conffile, so they start with the same settings.

## Choose the listening port and interface

The server listens on `HSYNC_PORT` (default `9753`); HSYNC clients connect over
`https://` only.

The bind address is `HSYNC_HOST`, **`127.0.0.1` (loopback) by default**, so
after install the API answers on this host only. To serve the network, set it
in the conffile:

```bash
sudo sed -i 's|^#HSYNC_HOST=127.0.0.1|HSYNC_HOST=0.0.0.0|' \
  /etc/hsync-server/hsync-server.conf
```

A cleartext bind on a routable interface (TLS disabled and no proxy in front)
is refused at startup: enable `HSYNC_SSL_ENABLED=true` first, or
`HSYNC_ALLOW_PLAINTEXT=true` when a TLS-terminating proxy is the only path.

- Default: leave `HSYNC_PORT` unset and enter the bare host name in the client
  (e.g. `rdv`); the client expands it to `https://rdv:9753`.
- Port 443: uncomment `HSYNC_PORT=443` in the conffile and enter `rdv:443` in
  the client. The unit grants `CAP_NET_BIND_SERVICE`, so the unprivileged
  `_hsync-server` user can bind it.
- Behind a reverse proxy: keep `HSYNC_SSL_ENABLED=false` and the default
  loopback bind, or set `HSYNC_ALLOW_PLAINTEXT=true` when the proxy runs in
  another container — see [Reverse proxy](reverse-proxy.md).

Start the service with `systemctl`, not by running the binary as root: files a
root run creates in `/var/lib/hsync-server` (TLS identity, state DB) and
`/var/log/hsync-server` (log file) stay root-owned and the `_hsync-server`
service then cannot use them. Fix leftovers with:

```bash
sudo chown -R _hsync-server:_hsync-server \
  /var/lib/hsync-server/state /var/lib/hsync-server/certs \
  /var/log/hsync-server
```

## Start the service

```bash
sudo systemctl enable --now hsync-server.service
sudo systemctl status hsync-server.service
```

## Verify the server is healthy

```bash
curl --insecure https://localhost:9753/health && echo "SERVER OK!"
```

## Export the certificate for clients

```bash
sudo hsync-server admin tls fingerprint
sudo cp /var/lib/hsync-server/certs/server.crt ./server.crt
```

The command prints the fingerprint as `sha256:<hex>`, the form clients pin with
`hsync trust server add`. Verify it out of band before trusting it.

## Connect your clients

Run every `admin` command with `sudo`: it reads the root-only conffile, then
works as the service user, so the files it creates stay readable by the
service. Without `sudo` it cannot read the conffile and stops. The commands work
while the service runs.

Create one account per client, create the bucket, and grant access:

```bash
sudo hsync-server admin client add --name CLIENT_NAME --role client
sudo hsync-server admin bucket create --bucket BUCKET
sudo hsync-server admin bucket grant --bucket BUCKET --client CLIENT_NAME
```

Then, on each device, pin the server identity first: the packaged server uses a
self-signed certificate, so clients authenticate it by fingerprint.

```bash
hsync trust server add SERVER_HOST:9753 sha256:FINGERPRINT
export HSYNC_API_KEY="hs_ACCOUNT_ID_ACCOUNT_SECRET"
hsync server --server-url SERVER_HOST:9753 \
  -b BUCKET -p /path/to/dir
```

`FINGERPRINT` is the `sha256:<hex>` value printed above. A bare host expands to
port `9753` (use `:443` if you set `HSYNC_PORT=443`).

In HSYNC Desktop the same decision is **Identity check**, in the share's
**Connection** tab (**File → Manage shares…**, Server mode). The default,
**Automatic (recommended)**, works with this certificate: it remembers the first
fingerprint it sees and refuses a later change. Choose **Ask on first use** to
compare the fingerprint with the value printed above before you trust it. Behind
a reverse proxy with a certificate from a public CA, keep the default and skip
the pin. See
[Trust, fingerprints and identity checks](https://github.com/albertsdk/hsync-desktop/blob/main/docs/choose-trust.md).

> Full command reference: [Roles and Permissions](roles-and-permissions.md).

## Open the web admin console

The console is part of the package and on by default. Open it at
`https://localhost:9753/admin/` on the server (`http://localhost:9753/admin/`
while TLS is off) and sign in with the value of `HSYNC_ADMIN_KEY`:

```bash
sudo grep '^HSYNC_ADMIN_KEY=' /etc/hsync-server/hsync-server.conf
```

The form also takes the full token of the built-in admin,
`hs_HsyncAdminBuiltinId01_<HSYNC_ADMIN_KEY>`, or of any other admin account. If
the service was started with `HSYNC_ADMIN_KEY` empty, the server generated a
one-time token instead:

```bash
sudo cat /var/lib/hsync-server/state/builtin_admin_token
```

After a fresh install the console answers only from the server itself. From
another machine, either forward the port over SSH and open
`https://localhost:9753/admin/` there (`http://` while TLS is off):

```bash
ssh -L 9753:127.0.0.1:9753 user@server
```

or list that machine's network in the conffile and restart the service (the
list also limits where admin tokens are accepted):

```bash
sudo sed -i \
  's|^#HSYNC_ADMIN_ALLOWED_NETWORKS=.*|HSYNC_ADMIN_ALLOWED_NETWORKS=192.168.1.0/24|' \
  /etc/hsync-server/hsync-server.conf
sudo systemctl restart hsync-server.service
```

With the self-signed certificate the browser warns before the first visit:
compare the fingerprint it shows with `sudo hsync-server admin tls fingerprint`
before you continue. The session cookie is `Secure`, so over a network the
console needs HTTPS; plain HTTP works only on `localhost`. See
[Web admin console](web-console.md).

## Manage and update

```bash
sudo systemctl status hsync-server.service
sudo journalctl -u hsync-server.service -f
sudo systemctl restart hsync-server.service
```

To update, install the newer `.deb` over the existing one (`sudo dpkg -i …`);
the conffile and data are preserved. Review the release notes and back up
`/var/lib/hsync-server` first. See
[Operations → Upgrade](operations.md#upgrade-guide).

## Next

- Prefer containers? [Installer script](getting-started-script.md) or
  [Docker](getting-started-docker.md).
- Running directly from a clone? [From source](getting-started-source.md).

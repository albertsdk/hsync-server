# Getting Started — Installer script

The `install.sh` installer is the recommended way to get a private server
running: it downloads the released container image, generates the secrets,
keeps bucket data and certificates in a plain host directory, and checks that
the server becomes healthy.

> This profile uses a persistent self-signed certificate: suitable for a
> trusted private LAN, not for exposing HSYNC directly to the Internet. For a
> public server, follow the [Production Deployment Guide](deployment.md).

## Prerequisites

- <img src="assets/os/linux.svg" alt="Linux" width="16" height="16"> <img src="assets/os/apple.svg" alt="macOS" width="16" height="16"> Linux or macOS with Docker Engine or Docker Desktop running
- Docker Compose v2 (`docker compose version`)
- OpenSSL
- `curl` and `sha256sum` for the verified download shown below
- `cosign` on `PATH` — the installer verifies the container image's Sigstore
  signature before starting the server. If it is missing, the installer prints
  the install command for your platform and stops before writing any file; see
  [Install cosign](#install-cosign). `--no-verify` skips the check.

Docker must already be installed. If Docker, the Compose v2 plugin or the daemon
is missing, the installer stops before writing anything and prints the install
commands for your platform. It never installs Docker and never invokes `sudo`.
See the [FAQ](faq.md#installer-fails-with-required-command-not-found-docker).

### Docker installed as a snap

The snap-packaged `docker` cannot read hidden paths under `$HOME`, such as the
default install directory `~/.local/share/hsync-server`. With a snap `docker`,
the installer automatically falls back to `$HOME/hsync-server`. If you passed
`--install-dir` explicitly, it stops before writing anything and asks you to
re-run with a non-hidden directory:

```bash
curl -fsSL https://github.com/albertsdk/hsync-server/releases/latest/download/install.sh \
  | bash -s -- --install-dir "$HOME/hsync-server"
```

Installing Docker Engine (<https://docs.docker.com/engine/install/>) instead of
the snap avoids the problem.

## Install

### Quick install (one command, latest stable release)

```bash
curl -fsSL https://github.com/albertsdk/hsync-server/releases/latest/download/install.sh | bash
```

The default installation listens on `localhost` only — see
[LAN setup](#lan-setup) below to bind a LAN address.

### Verified install (checksum)

To verify the download before running it:

```bash
curl -fLO "https://github.com/albertsdk/hsync-server/releases/latest/download/install.sh"
curl -fLO "https://github.com/albertsdk/hsync-server/releases/latest/download/SHA256SUMS"
sha256sum --ignore-missing -c SHA256SUMS
chmod 700 install.sh
./install.sh
```

On macOS, use `shasum -a 256 install.sh` and compare the result with the
matching line in `SHA256SUMS`.

The default installation:

- stores configuration in `~/.local/share/hsync-server`;
- runs the latest stable `ghcr.io/albertsdk/hsync-server:vX.Y.Z` image;
- listens on port `9753` on localhost only;
- enables built-in HTTPS with a persistent self-signed certificate;
- stores files, causal state and certificates in the plain host directory
  `<install-dir>/hsync-data` (back it up; restore it to migrate);
- generates the built-in admin secret locally without printing it.

### Verify the container image

Before starting the server, the installer verifies the released image's
**Sigstore (cosign) signature** and refuses an image whose signature does not
match. The check runs before any file is written. The verified reference is
resolved to the signed **manifest digest**, which is what the installer stores
in `.env`, so a tag repointed on the registry later cannot reach the running
container. The digest is printed as `Pinned image digest: sha256:…`.

To pin a specific digest instead, pass exactly 64 lowercase hex characters:

```bash
./install.sh --image-digest "sha256:DIGEST_HEX64"
```

#### Install cosign

Releases are signed with the **cosign v3** bundle format: use the latest
`cosign`, because a v2 binary reports that the image carries no signature.

The official prebuilt binary works on any Linux distribution. The asset name
ends with the CPU: `amd64`, `arm64` or `arm` (32-bit ARM).

```bash
curl -fsSLo /tmp/cosign \
  "https://github.com/sigstore/cosign/releases/latest/download/cosign-linux-amd64"
sudo install -m 0755 /tmp/cosign /usr/local/bin/cosign
cosign version
```

Arch Linux and Alpine ship `cosign` as a package:

```bash
sudo pacman -S cosign
```

```bash
sudo apk add cosign
```

On macOS, install it with Homebrew:

```bash
brew install cosign
```

#### Skip the verification

If you cannot install `cosign`, `--no-verify` skips the check (the image is then
trusted on the registry reference alone). With the one-line install the option
goes after `bash -s --`:

```bash
curl -fsSL https://github.com/albertsdk/hsync-server/releases/latest/download/install.sh \
  | bash -s -- --no-verify
```

With a downloaded copy of the script, pass the flag directly:

```bash
./install.sh --no-verify
```

### LAN setup

To connect from other devices on a private LAN, provide the server's LAN address
on the **first installation**; the generated certificate then contains a
matching IP Subject Alternative Name:

```bash
curl -fsSL https://github.com/albertsdk/hsync-server/releases/latest/download/install.sh \
  | bash -s -- --bind-address 192.168.1.20
```

The installer refuses to change the address later because the certificate
identifies the original one. Moving to another IP requires a certificate
rotation or a separate installation.

To install a **specific version**, download the installer from that release
(replace `latest/download` with `download/vX.Y.Z`) or run
`./install.sh --version v1.0.0`. `--version latest` pins the latest stable
release. `./install.sh --help` lists the version, port, install-directory and
image-verification options.

## Verify the server is healthy

The installer waits for the container health check. You can verify it again:

```bash
curl --insecure https://localhost:9753/health && echo "SERVER OK!"
```

## Export the certificate for clients

Read the built-in admin secret locally:

```bash
grep '^HSYNC_ADMIN_KEY=' "$HOME/.local/share/hsync-server/.env"
```

> On first start the server creates the built-in admin account with token
> `hs_HsyncAdminBuiltinId01_<secret>` (silent when `HSYNC_ADMIN_KEY` is set).
> See [Roles and Permissions → Built-in admin](roles-and-permissions.md#built-in-admin-account).

Export the public certificate to each client:

```bash
INSTALL_DIR="$HOME/.local/share/hsync-server"
cd "$INSTALL_DIR"
docker compose exec server python -m hsync_server admin tls fingerprint
docker compose cp server:/project/data/certs/server.crt ./server.crt
```

The command prints the fingerprint as `sha256:<hex>`, the form clients pin with
`hsync trust server add`. Verify it out of band before trusting it. Rotate it
later with `docker compose exec server python -m hsync_server admin tls rotate`.

## Connect your clients

Create one account per client, create the bucket, and grant access:

```bash
INSTALL_DIR="$HOME/.local/share/hsync-server"
cd "$INSTALL_DIR"

docker compose exec server python -m hsync_server admin client add --name CLIENT_NAME --role client
docker compose exec server python -m hsync_server admin bucket create --bucket BUCKET
docker compose exec server python -m hsync_server admin bucket grant --bucket BUCKET --client CLIENT_NAME
```

Then, on each device, configure the client:

```bash
export HSYNC_API_KEY="hs_ACCOUNT_ID_ACCOUNT_SECRET"
hsync server --server-url server.example.com \
  -b photos -p /path/to/dir \
  --ca-cert /trusted/path/server.crt
```

- `server.example.com` — the server hostname (`--server-url`; `https://` is implied);
- `-b` — the bucket created above;
- `-p` — local directory to sync;
- `--ca-cert` — the exported certificate.

> Full command reference: [Roles and Permissions](roles-and-permissions.md).
> Client options: [client Getting Started](https://github.com/albertsdk/hsync-client/blob/main/docs/getting-started.md).

## Open the web admin console

The image ships the [web admin console](web-console.md) under `/admin/`. It
answers only to the networks in `HSYNC_ADMIN_ALLOWED_NETWORKS`, or to loopback
when that list is empty, and inside the container your browser is not
loopback: a request to the published port reaches the server from the Docker
network's gateway. List that gateway, and any LAN you administer from:

```bash
cd "$HOME/.local/share/hsync-server"
GATEWAY="$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}' "$(docker compose ps -q server)")"
echo "HSYNC_ADMIN_ALLOWED_NETWORKS=${GATEWAY}/32" >> .env
docker compose up -d --wait
```

Then open `https://localhost:9753/admin/` on the Docker host and sign in with
the admin token. From another machine, add its network to the same list
(comma-separated), or forward the port over SSH. The list bounds admin tokens
too: an admin token sent from any other address is refused.

## Manage and update

```bash
INSTALL_DIR="$HOME/.local/share/hsync-server"
cd "$INSTALL_DIR"
docker compose ps
docker compose logs -f
docker compose restart
docker compose down
docker compose up -d --wait
```

`docker compose down` keeps the data directory. To update, download the
installer from the target release, verify it, and run it again with the same
installation directory: it updates the pinned image and keeps secrets and data.

```bash
./install.sh
```

Review the release notes and back up the buckets first. See
[Operations → Upgrade](operations.md#upgrade-guide) for details.

## Next

- Prefer to manage containers yourself? [Docker / Compose](getting-started-docker.md).
- No Docker host? [Debian package](getting-started-deb.md) or
  [run from source](getting-started-source.md).

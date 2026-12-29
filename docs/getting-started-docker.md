# Getting Started — Docker / Compose (manual)

Use this method when you already manage containers, want to run the released
image with your own Compose setup, or want to build the image from source. For
the one-command installer, see [installer script](getting-started-script.md).

> The quick start uses a persistent self-signed certificate: suitable for a
> trusted private LAN, not for exposing HSYNC directly to the Internet. For a
> public server, follow the [Production Deployment Guide](deployment.md).

## Prerequisites

- <img src="assets/os/linux.svg" alt="Linux" width="16" height="16"> <img src="assets/os/apple.svg" alt="macOS" width="16" height="16"> Linux or macOS with Docker Engine or Docker Desktop running
- Docker Compose v2 (`docker compose version`)
- OpenSSL (to generate the admin secret)
- `cosign` (to verify the released image signature; see
  [Install cosign](getting-started-script.md#install-cosign))

## Install

### With the released image (manual Compose)

Download `compose.yaml` from the release, create a private `.env` beside it, and
start it:

```dotenv
HSYNC_IMAGE=ghcr.io/albertsdk/hsync-server:v1.0.0
HSYNC_BIND_ADDRESS=192.168.1.20
HSYNC_CERT_HOSTNAME=192.168.1.20
# Generate the admin secret with: openssl rand -hex 32
HSYNC_ADMIN_KEY=ADMIN_SECRET_64_HEX
HSYNC_SSL_ENABLED=true
```

Protect the configuration, then verify and start it. The verified tag is
resolved to the manifest digest cosign signed, and **that** digest must go in
`.env`: a tag can be repointed after the check, a digest cannot.

```bash
chmod 600 .env compose.yaml
DIGEST="$(cosign verify \
  --certificate-identity-regexp '^https://github\.com/albertsdk/hsync-server/\.github/workflows/release\.yml@refs/tags/.*$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  "ghcr.io/albertsdk/hsync-server:v1.0.0" 2>/dev/null |
  sed -n 's/.*"docker-manifest-digest"[[:space:]]*:[[:space:]]*"\(sha256:[0-9a-f]\{64\}\)".*/\1/p' |
  head -n 1)"
test -n "$DIGEST" || { echo "cosign reported no digest" >&2; exit 1; }
sed -i "s|^HSYNC_IMAGE=.*|HSYNC_IMAGE=ghcr.io/albertsdk/hsync-server@$DIGEST|" .env
mkdir -p hsync-data  # owned by you: Docker would create it as root
docker compose config --quiet
docker compose pull
docker compose up -d --wait
```

Use the release `SHA256SUMS` file to verify `compose.yaml`. Do not mix a Compose
file from one release with an image from another without reviewing the release
notes.

### Quick container (diagnostic only)

A temporary `docker run` for a short image or health-check diagnostic only: it
has no persistent TLS identity:

```bash
docker run --rm -d --name hsync-server-test \
  -p 127.0.0.1:9753:9753 \
  -e HSYNC_ADMIN_KEY="$(openssl rand -hex 32)" \
  -e HSYNC_ALLOW_PLAINTEXT=true \
  ghcr.io/albertsdk/hsync-server:v1.0.0
curl http://127.0.0.1:9753/health
docker stop hsync-server-test
```

The endpoint is plaintext (the image binds `0.0.0.0` inside the container, so
the server refuses to start without `HSYNC_ALLOW_PLAINTEXT=true`) and published
on localhost only. HSYNC clients refuse to send API keys over HTTP, so do not
use this as a deployment.

### Build the image from source

The source build requires `hsync-server` and `hsync-common` as sibling
repositories. From the `hsync-server` checkout:

```bash
cp dev.env.example dev.env
./docker.sh build
./docker.sh start --env-file dev.env
```

`docker.sh start` only starts an already built image. `./docker.sh` also
supports `stop`, `restart`, `status`, `logs -f`, `shell` and `clean`. See the
[Developer Guide](internal/developer.md) for the repository setup.

## Verify the server is healthy

```bash
curl --insecure https://localhost:9753/health && echo "SERVER OK!"
```

With the manual Compose setup, the certificate lives under
`<data-dir>/certs/server.crt`; export it and connect clients exactly as in
[Installer script → Export the certificate](getting-started-script.md#export-the-certificate-for-clients).
The admin CLI is `docker compose exec server python -m hsync_server admin …` with
Compose and `./docker.sh shell`, then `python -m hsync_server admin …` inside, for an image
started by `docker.sh` — see
[Roles and Permissions](roles-and-permissions.md).

## Open the web admin console

The image ships the [web admin console](web-console.md) under `/admin/`. It
answers only to the networks in `HSYNC_ADMIN_ALLOWED_NETWORKS`, or to loopback
when that list is empty, and inside the container your browser is not
loopback: a request to the published port reaches the server from the Docker
network's gateway. List that gateway, and any LAN you administer from:

```bash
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
docker compose ps
docker compose logs -f
docker compose restart
docker compose down
docker compose up -d --wait
```

`docker compose down` keeps the data directory. To update, pull the new image
tag (or rebuild with `./docker.sh build`) and bring the stack up again. Review
the release notes and back up the data directory first. See
[Operations → Upgrade](operations.md#upgrade-guide).

## Next

- Prefer the automated installer? [Installer script](getting-started-script.md).
- No Docker host? [Debian package](getting-started-deb.md) or
  [run from source](getting-started-source.md).

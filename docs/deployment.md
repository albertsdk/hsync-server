# HSYNC Server — Deployment Guide

How to deploy the HSYNC Server in production: Docker Compose with automatic
TLS, a reverse proxy, or a systemd service.

> For backup, upgrade and monitoring see the [Operations Guide](operations.md).
> For a private-LAN quick start, use the
> [installer script](getting-started-script.md) or
> [Docker](getting-started-docker.md); other methods are in the
> [Getting Started chooser](getting-started.md).

---

## Table of Contents

- [System Requirements](#system-requirements)
- [Build from Source with `docker.sh`](#build-from-source-with-dockersh)
- [Docker Compose (recommended for production)](#docker-compose-recommended-for-production)
- [Reverse Proxy Configuration](#reverse-proxy-configuration)
- [Systemd Service (without Docker)](#systemd-service-without-docker)
- [Troubleshooting](#troubleshooting)

---

## System Requirements

### Minimum

| Resource | Value |
|----------|-------|
| CPU | 1 core (x86_64 or arm64) |
| RAM | 256 MB |
| Disk | 1 GB free (plus storage for your files) |
| OS | <img src="assets/os/linux.svg" alt="Linux" width="16" height="16"> Linux (kernel ≥ 4.15), <img src="assets/os/apple.svg" alt="macOS" width="16" height="16"> macOS, or <img src="assets/os/windows.svg" alt="Windows" width="16" height="16"> Windows (WSL2) |

### Recommended

| Resource | Value |
|----------|-------|
| CPU | 2 cores |
| RAM | 1 GB |
| Disk | SSD, with at least 10% free space above your expected storage needs |


---

## Build from Source with `docker.sh`

The [`docker.sh`](../docker.sh) script builds the image and manages the
container, data directory and SSL configuration. It is meant for source
deployments; use the [installer script](getting-started-script.md) unless you
need a local build.

### Available commands

```bash
./docker.sh build       # Build the Docker image
./docker.sh start       # Start the container
./docker.sh stop        # Stop the container
./docker.sh restart     # Restart the container
./docker.sh status      # Show container status
./docker.sh logs        # Show container logs (use -f to follow)
./docker.sh shell       # Open a shell in the running container
./docker.sh clean       # Remove container, image, and the TLS key material (keeps data)
./docker.sh clean --all # Also drop the host data directory (ALL user data lost)
```

> **Data lives on the host in a single data directory**, `hsync-data/` next to
> the script by default (override with `HSYNC_DATA_DIR`): `buckets/` for your
> files, `state/` for the causal database and `certs/` for the TLS identity.
> The container runs as your UID/GID, so no `chown` is needed. Backup and
> migration are a copy of that directory (see
> [Operations Guide](operations.md#persistent-data)).

### Build and start from source

```bash
# 1. Build the image (first time only, or after pulling changes)
./docker.sh build

# 2. Create your env file from the template, then start the server
cp prod.env.example prod.env
./docker.sh start --env-file prod.env

# 3a. The script waits for the server to answer /health and prints the URL to use:
#     ✓ HSYNC Server is live → https://localhost:9753
#     ✓ API documentation: https://localhost:9753/docs   (only when HSYNC_ENABLE_DOCS=true)
#     ⚠ Self-signed certificate: use curl -k or accept the browser warning
#
# 3b. Optional manual check:
./docker.sh status

# 4. View logs (the startup log also prints "Serving at <url>" lines)
./docker.sh logs -f

# 5. Smoke test (self-signed cert, hence -k)
curl -k https://localhost:9753/health && echo "SERVER OK!"
```

> The printed URL is **https** when `HSYNC_SSL_ENABLED=true` (the default in
> `dev.env.example` and `prod.env.example`), otherwise http. The interactive API
> docs are off by default because they map the whole API for anyone who reaches
> it; set `HSYNC_ENABLE_DOCS=true` in your env-file to browse them.

### Container logging

Inside a container the server logs to stdout (`docker logs`,
`docker compose logs`) without colors (the [`NO_COLOR`](https://no-color.org)
variable is also honored), and at startup it logs a line like:

```text
Runtime environment: container=docker (via /.dockerenv), mem_limit=512.0 MB, cpu_quota=1.5 cores, tty=no
```

For log aggregation, set `HSYNC_LOG_FORMAT=json`.

### Passing environment variables

Pass a file of `HSYNC_*` variables with `--env-file`:

```bash
./docker.sh start --env-file prod.env
```

A few variables can also come from the shell: `HSYNC_ADMIN_KEY`,
`HSYNC_SSL_ENABLED`, `HSYNC_SSL_CERTFILE`, `HSYNC_SSL_KEYFILE`,
`HSYNC_SSL_CERT_DIR` and `HSYNC_HOST` are forwarded to Docker by name, which
keeps secrets off the command line. Any other setting goes in the env-file:

```bash
export HSYNC_ADMIN_KEY="$(openssl rand -hex 32)"
export HSYNC_SSL_ENABLED=true
./docker.sh start
```

### SSL/TLS with `docker.sh`

Enable HTTPS/WSS with the SSL variables (all `HSYNC_SSL_*` variables are
forwarded; see [README → Environment Variables](README.md#environment-variables)):

```bash
HSYNC_SSL_ENABLED=true \
HSYNC_ADMIN_KEY=secret \
./docker.sh start
```

### Restart with the same configuration

`./docker.sh restart` reuses the `--env-file` of the last `start`:

```bash
./docker.sh start --env-file prod.env
# ... make configuration changes to prod.env ...
./docker.sh restart   # reuses prod.env automatically
```

### Clean up

```bash
./docker.sh clean
```

This removes the container, the Docker image and the `certs/` subdirectory (the
next start generates a fresh self-signed certificate). `buckets/` and `state/`
are **kept**; `./docker.sh clean --all` also deletes them, **with all user
data**.

---

## Docker Compose (recommended for production)

For automatic TLS via Let's Encrypt, use Docker Compose with a reverse proxy.
This example uses Caddy.

```yaml
# docker-compose.yml
services:
  hsync-server:
    image: ghcr.io/albertsdk/hsync-server:v1.0.0
    container_name: hsync-server
    restart: unless-stopped
    expose:
      - "9753"
    env_file:
      - ./prod.env
    user: "1000:1000"
    volumes:
      - ./hsync-data/buckets:/project/buckets
      - ./hsync-data/state:/project/state
      - ./hsync-data/certs:/project/certs
      - ./hsync-data/logs:/project/logs
    healthcheck:
      test:
        - CMD
        - python
        - -c
        - 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:9753/health", timeout=5)'
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 10s
    networks:
      - hsync-net

  caddy:
    image: caddy:2-alpine
    container_name: hsync-caddy
    restart: unless-stopped
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy-data:/data
      - caddy-config:/config
    networks:
      - hsync-net
    depends_on:
      - hsync-server

volumes:
  caddy-data:
  caddy-config:

networks:
  hsync-net:
    driver: bridge
```

### Caddyfile

```caddy
# Caddyfile
your-domain.com {
    reverse_proxy hsync-server:9753
}
```

Caddy provisions and renews Let's Encrypt certificates. Replace
`your-domain.com` with your domain.

> **Healthcheck**: it probes plain HTTP because the proxy terminates TLS. If you
> enable the built-in TLS (`HSYNC_SSL_ENABLED=true`) instead, probe
> `https://127.0.0.1:9753/health` with certificate verification disabled
> (self-signed certificate), or the healthcheck fails.

> **Plaintext behind the proxy**: the server refuses a cleartext bind on a
> routable interface, so this stack needs `HSYNC_ALLOW_PLAINTEXT=true` in
> `prod.env` (below). It is safe here because the service is only `expose`d to
> `hsync-net` and Caddy is the single entry point. Never publish the plaintext
> port.

### Environment file (`prod.env`)

```dotenv
# prod.env — generate the admin secret with: openssl rand -hex 32
HSYNC_ADMIN_KEY=ADMIN_SECRET_64_HEX
HSYNC_LOG_FORMAT=json
HSYNC_LOG_FILE=/project/logs/hsync-server.log
HSYNC_LOG_ROTATION=100 MB
HSYNC_LOG_RETENTION=30 days
HSYNC_TOMBSTONE_TTL_DAYS=30
# Exact proxy IPs only (CIDR ranges are not supported): the proxy's address on hsync-net
HSYNC_TRUSTED_PROXIES=172.18.0.2
# Reverse proxy terminates TLS and is the only reachable path to the server.
# Drop this line if you enable the built-in TLS terminator instead.
HSYNC_ALLOW_PLAINTEXT=true
```

### Start the stack

```bash
docker compose up -d
```

---

## Reverse Proxy Configuration

Run an Internet-facing server behind a reverse proxy that terminates HTTPS; the
built-in TLS is meant for a trusted private LAN. The
[Reverse Proxy Guide](reverse-proxy.md) has Nginx and Traefik examples; Caddy is
in the [Docker Compose](#docker-compose-recommended-for-production) section.

---

## Systemd Service (without Docker)

To run the server without Docker, install it via Poetry and manage it with
systemd.

> On Debian/Ubuntu, the [Debian package](getting-started-deb.md) automates this
> whole section.

### Install

```bash
# Create the service account and sibling checkout layout
sudo useradd --system --home /opt/hsync --shell /usr/sbin/nologin hsync
sudo install -d -o hsync -g hsync /opt/hsync
sudo -u hsync git clone https://github.com/albertsdk/hsync-server.git /opt/hsync/hsync-server
sudo -u hsync git clone https://github.com/albertsdk/hsync-common.git /opt/hsync/hsync-common

# Install dependencies with Poetry (see CONTRIBUTING.md for the source-setup
# steps) and create the in-project virtualenv
cd /opt/hsync/hsync-server

# Create required directories
sudo -u hsync mkdir -p /opt/hsync/{buckets,state,certs,logs}
```

Create `/opt/hsync/prod.env` with a strong `HSYNC_ADMIN_KEY` and these host
paths. If a reverse proxy terminates TLS, keep built-in SSL disabled:

```dotenv
# Generate the admin secret with: openssl rand -hex 32
HSYNC_ADMIN_KEY=ADMIN_SECRET_64_HEX
HSYNC_BUCKETS=/opt/hsync/buckets
HSYNC_STATE_DIR=/opt/hsync/state
HSYNC_SSL_CERT_DIR=/opt/hsync/certs
HSYNC_LOG_FILE=/opt/hsync/logs/hsync-server.log
```

Protect it with `sudo chown hsync:hsync /opt/hsync/prod.env` and
`sudo chmod 600 /opt/hsync/prod.env`.

### Systemd unit

```ini
# /etc/systemd/system/hsync-server.service
[Unit]
Description=HSYNC Server
After=network.target

[Service]
Type=simple
User=hsync
Group=hsync
WorkingDirectory=/opt/hsync/hsync-server
EnvironmentFile=/opt/hsync/prod.env
ExecStart=/opt/hsync/hsync-server/.venv/bin/hsync-server
Restart=on-failure
RestartSec=5
StandardOutput=journal
StandardError=journal

# Security hardening
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true
ReadWritePaths=/opt/hsync/buckets /opt/hsync/state /opt/hsync/certs /opt/hsync/logs

[Install]
WantedBy=multi-user.target
```

### Enable and start

```bash
sudo systemctl daemon-reload
sudo systemctl enable hsync-server
sudo systemctl start hsync-server
sudo systemctl status hsync-server
```

---

## Troubleshooting

### Container won't start

**Port already in use:**
```bash
# Check what is using port 9753
sudo lsof -i :9753
# Or change the port with HSYNC_PORT in your env file
```

**Container exits immediately:**
```bash
./docker.sh logs
```
Common causes:
- `HSYNC_ADMIN_KEY` malformed: it must be exactly 64 lowercase hex characters
  (`openssl rand -hex 32`). `./docker.sh start` requires it; with a plain
`docker run` or Compose, when unset, the server generates a secret itself:
  the token goes to stderr on a TTY, otherwise to
  `<state_dir>/builtin_admin_token` (mode 0600).
- Volume permissions: `./docker.sh` and the Compose template run the container
  as your UID/GID (`HSYNC_UID`/`HSYNC_GID`). If you mount custom host
  directories, make them writable by that user.

### Clients cannot connect

**Connection refused:**
```bash
# Verify the server is listening (-k: self-signed certificate)
curl -k https://localhost:9753/health && echo "SERVER OK!"

# Check firewall rules
sudo ufw status
# Open the port if needed
sudo ufw allow 9753/tcp
```

**TLS certificate error:**
- Check that the reverse proxy is configured and its certificate is valid.
- Clients connecting to a self-signed certificate need `--ca-cert` or
  `--insecure`; see
  [Server Connection Options](https://github.com/albertsdk/hsync-client/blob/main/docs/configuration-server.md#server-connection-options).

**Authentication failure (`401` / WS close `4003`):**
- The client must present a valid account token (`hs_<id>_<secret>`) in its
  `HSYNC_API_KEY`. Never set `HSYNC_ADMIN_KEY` on clients; it is a server-side
  secret.
- Issue tokens with the admin CLI on the server host, e.g.
  `sudo hsync-server admin client add --name CLIENT_NAME --role client` on a
  package; see
  [Roles and Permissions → Invoke the CLI](roles-and-permissions.md#invoke-the-cli-on-your-installation).
- Check the server logs for authentication failures.

**Wrong WebSocket endpoint:**
The WebSocket URL is `wss://host:9753/api/v1/buckets/{bucket}/events/{cid}`, and
the first message must be an `auth` frame (see [Authentication](authentication.md)).

### Where to find server logs

| Deployment | Log location |
|------------|-------------|
| Docker (via `docker.sh`) | `./docker.sh logs` or `./docker.sh logs -f` |
| Docker Compose | `docker compose logs hsync-server` |
| Systemd | `journalctl -u hsync-server` |
| Direct (Poetry) | stdout/stderr, or the configured log file |

### Debug mode

```bash
HSYNC_LOG_LEVEL=debug ./docker.sh start
```

Or set `HSYNC_LOG_LEVEL=debug` in your env-file.

---

## See also

- [Operations Guide](operations.md) — backup, upgrade, monitoring.
- [Getting Started](getting-started.md) — chooser between the install methods.
- [From source](getting-started-source.md) — clone and run, or a standalone binary.
- [API Reference](api.md) — REST + WebSocket contract.
- [Reverse Proxy Guide](reverse-proxy.md) — nginx and Traefik.
- [FAQ](faq.md) — frequently asked questions.

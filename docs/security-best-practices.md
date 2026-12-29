# HSYNC Server — Security Best Practices

Hardening recommendations for production HSYNC Server deployments.

> The [SECURITY.md](../SECURITY.md) file covers supported versions and how to
> report vulnerabilities.

## Table of Contents

- [Account and Key Management](#account-and-key-management)
- [Network Exposure](#network-exposure)
- [Information Disclosure](#information-disclosure)
- [TLS Configuration](#tls-configuration)
- [Filesystem Permissions](#filesystem-permissions)
- [Rate Limiting](#rate-limiting)
- [Storage Quota](#storage-quota)
- [Request Body Limits](#request-body-limits)
- [WebSocket Hardening](#websocket-hardening)
- [Logging & Auditing](#logging--auditing)
- [Checklist](#checklist)

---

## Account and Key Management

Accounts, roles and tokens are described in
[Roles and Permissions](roles-and-permissions.md).

### Generate a strong admin secret

The built-in admin secret (`HSYNC_ADMIN_KEY`) must be exactly 64 lowercase hex
characters:

```bash
openssl rand -hex 32
# → 3f9c2b7a... (64 hex chars)
```

### Rotate keys

Rotate an account's key periodically (e.g. every 90 days) and immediately if a
key is suspected compromised. No server restart is needed:

```bash
sudo hsync-server admin client rotate-key \
  --name ACCOUNT --grace 3600
```

`--grace` keeps the old key valid for that many seconds so clients can migrate
without a hard disconnect. It applies only to a key that is still valid:
rotating an expired key never revives it. When the window lapses, every REST
and WebSocket connection using the old key stops working. To revoke access
outright, run `sudo hsync-server admin client disable --name ACCOUNT`. On
another installation use its invocation instead — see
[Roles and Permissions → Invoke the CLI](roles-and-permissions.md#invoke-the-cli-on-your-installation).

### Never expose tokens or secrets

- Store `HSYNC_ADMIN_KEY` only in `prod.env`, never in shell history or
  version control. The local `dev.env` / `prod.env` are gitignored; start from
  the committed `dev.env.example` / `prod.env.example`.
- In automated deployments, inject secrets from a secrets manager (Vault, SOPS,
  etc.).

---

## Network Exposure

### Only expose ports 80 and 443

The server listens on `127.0.0.1:9753` by default. **Never expose this port
directly to the internet.** Put a reverse proxy in front:

```text
Internet ──► Reverse Proxy (:443) ──► HSYNC Server (:9753, localhost only)
```

Binding a routable interface requires an explicit `HSYNC_HOST` (or `--host`),
and a **cleartext** bind there is refused at startup unless
`HSYNC_ALLOW_PLAINTEXT=true` says a TLS-terminating proxy is the only reachable
path. Keep the default loopback bind for a proxy on the same host; set the
opt-in only for a proxy that reaches the server over a private container
network.

In Docker Compose, use `expose` (not `ports`) for the hsync-server service:

```yaml
hsync-server:
  expose:
    - "9753"           # internal only
  # Do NOT add:
  # ports:
  #   - "9753:9753"    # this exposes the port publicly
```

### Firewall rules

Minimal UFW rules for an Ubuntu/Debian server:

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp    # SSH
sudo ufw allow 80/tcp    # HTTP (redirect to HTTPS)
sudo ufw allow 443/tcp   # HTTPS
sudo ufw enable
```

> Port `9753` should **not** be opened. Only the reverse proxy (nginx, Caddy,
> Traefik) on ports 80/443 needs external access.

### Trusted proxies

If your reverse proxy is on a different host, list its exact IP in
`HSYNC_TRUSTED_PROXIES` (comma-separated; CIDR ranges are not expanded). The
server then takes the client address from `X-Forwarded-For` as the rightmost
hop that is not a trusted proxy, so a client cannot spoof its IP with a forged
header:

```dotenv
HSYNC_TRUSTED_PROXIES=10.0.0.5,10.0.0.6
```

Keep every proxy in the chain in the list. The default, `127.0.0.1,::1`, trusts
a proxy on the same host; listing another proxy replaces it, so keep the
loopback addresses too if a local proxy also forwards. The proxy must append the
client address (nginx `$proxy_add_x_forwarded_for`, as in
[Reverse proxy](reverse-proxy.md)): a proxy that sends no `X-Forwarded-For`
makes every client look like the proxy itself, and one that forwards the
client's header unchanged lets it choose its address. Without any proxy on the
host, set `HSYNC_TRUSTED_PROXIES=` (empty) so the header is never read.

### Restrict the admin token to your network

An admin token can create accounts and delete buckets. Accept it only from the
networks you administer from:

```dotenv
HSYNC_ADMIN_ALLOWED_NETWORKS=10.0.0.0/8,192.168.1.0/24
```

From any other address, an admin token gets `403` on the REST API and close
code `4003` on the WebSocket. `client` tokens are unaffected. Behind a reverse
proxy, the address checked is the one resolved through `HSYNC_TRUSTED_PROXIES`.

### Keep the web admin console on your admin networks

The web admin console (`/admin/`) answers only to the networks in
`HSYNC_ADMIN_ALLOWED_NETWORKS`, and **only to loopback when that list is
empty**. List your administration networks to reach it from another machine.
In a container, the browser arrives from the container bridge network, so list
that network too.

The console keeps the admin token out of the browser: the login exchanges it for
an `HttpOnly`, `Secure`, `SameSite=Strict` session cookie, and every
state-changing request must also carry a per-session CSRF token. Because the
cookie is `Secure`, open the console over HTTPS, or over `http://localhost` on
the server itself. Set `HSYNC_WEBUI_ENABLED=false` to turn it off.

---

## Information Disclosure

An unauthenticated caller should learn as little as possible about the build:
the exact version lets an automated scan pick a matching CVE. Everything that
identifies the server is off by default.

### Version headers are opt-in

`X-Server-Version` and `X-Protocol-Version` are sent only with
`HSYNC_EXPOSE_VERSION_HEADERS=true`. A client announcing an incompatible
`X-Protocol-Version` still receives `426`.

### API documentation is off by default

`/docs`, `/redoc` and `/openapi.json` exist only with `HSYNC_ENABLE_DOCS=true`.
Enabling them on a non-loopback bind logs a warning: they map the entire API
for anyone who reaches them.

### No framework fingerprint

The server does not send `Server: uvicorn`, and unknown paths or methods answer
a bare `{"error": "Not Found"}` / `{"error": "Method Not Allowed"}`.
Validation details go to the log only.

### Stored files never render in the server's origin

Every `/api/v1/`, `/health` and `/metrics` answer carries
`X-Content-Type-Options: nosniff` and
`Content-Security-Policy: default-src 'none'; frame-ancestors 'none'; sandbox`.
A peer can store any file, HTML and SVG included; opened in a browser, the
download is never sniffed into a page, runs no script and cannot be framed.
The web console keeps its own policy for its pages. A reverse proxy
needs no extra header for this.

### Hide the proxy's own banner too

The reverse proxy is the remaining component that advertises a version; see
[Reverse Proxy → Nginx](reverse-proxy.md#nginx) for the directives that strip
it.

> Obscurity is hygiene, not a security control. TLS, per-account tokens, rate
> limits and prompt upgrades are what protect the deployment.

---

## TLS Configuration

### Always use HTTPS in production

The built-in TLS (`HSYNC_SSL_ENABLED`) generates a persistent self-signed
certificate suitable for a **trusted private LAN**, not for exposing the server
to the Internet. For an Internet-facing deployment:

- Use a reverse proxy (nginx, Caddy, Traefik) with Let's Encrypt.
- Redirect all HTTP traffic to HTTPS.
- Set HSTS in the proxy config, for example in nginx:

```nginx
add_header Strict-Transport-Security "max-age=63072000; includeSubDomains; preload" always;
```

### Protocols and cipher suites

The built-in TLS listener accepts TLS 1.2 and TLS 1.3 only. Over TLS 1.2 it
offers only suites with ECDHE key exchange and an AEAD cipher (AES-GCM or
ChaCha20-Poly1305), so every session has forward secrecy and no CBC suite can
be negotiated; TLS 1.3 suites are all of that kind. Every HSYNC client supports
these. Give a reverse proxy the same policy, for example with nginx:

```nginx
ssl_protocols TLSv1.2 TLSv1.3;
ssl_ciphers ECDHE+AESGCM:ECDHE+CHACHA20;
```

### Client-side certificate verification

Use a valid CA-signed certificate (Let's Encrypt is free and automated).
Self-signed certificates need `--ca-cert` or `--insecure` on every client,
which is error-prone and insecure. Clients authenticate with account tokens,
not client certificates, and refuse to send a token over plain HTTP.

---

## Filesystem Permissions

### Docker data directory

`./docker.sh` and the Compose template run the container under your UID/GID
(`HSYNC_UID`/`HSYNC_GID`) and keep all state in one host directory
(`hsync-data/{buckets,state,certs}` by default), so no manual `chown` is
needed. If you use a custom bind mount owned by someone else, make it writable
by the configured user.

### Restrict access to environment files

```bash
chmod 600 prod.env dev.env
```

These files contain the admin secret. Only the user running the server should
read them.

### Isolate bucket storage

Put the data directory on a dedicated partition so the server cannot fill the
root filesystem:

```bash
# Example: mount a dedicated volume at /data/hsync
sudo mkdir -p /data/hsync/buckets /data/hsync/state
export HSYNC_BUCKETS=/data/hsync/buckets
export HSYNC_STATE_DIR=/data/hsync/state
```

---

## Rate Limiting

The defaults suit most deployments; adjust them to your workload:

| Variable | Default | When to increase |
|----------|---------|-----------------|
| `HSYNC_RATE_LIMIT_UPLOAD` | 200/min | Many clients uploading simultaneously |
| `HSYNC_RATE_LIMIT_DOWNLOAD` | 1000/min | High-traffic read-heavy workloads |
| `HSYNC_RATE_LIMIT_WS_MESSAGES` | 10/sec | High-frequency file change events |
| `HSYNC_RATE_LIMIT_AUTH` | 30/min | Many clients behind one public address (NAT) reconnecting at the same moment |
| `HSYNC_RATE_LIMIT_BUCKET_PROBE` | 10/hour | Users who often pick bucket names another account already holds |

Limits are counted per client network: an IPv4 address, or a whole IPv6 `/64`.
The `/64`s of one IPv6 `/48` share an aggregate token-verification budget of 16
times `HSYNC_RATE_LIMIT_AUTH`.

`HSYNC_RATE_LIMIT_AUTH` counts failed token verifications: a malformed token,
an unknown account or a wrong secret. A valid token costs nothing, so connected
clients are unaffected, even behind a shared NAT or IPv6 `/64`. Past the budget,
further failures get `429` over REST and a `1013` close over WebSocket until it
refills; a valid token is still accepted.

`HSYNC_RATE_LIMIT_BUCKET_PROBE` is counted per account. Bucket names are
global, so creating a bucket tells the caller whether a name is taken; a free
name costs a bucket of the caller's quota, a taken one nothing. Each refusal
for a name another account holds is charged, and past the budget every bucket
creation from the account gets `429` until it refills, so an account cannot
map the names of other tenants' buckets.

The `/health?size=` throughput probe is limited to 10 per minute per client
network; a client sends it only at start-up and after a reconnect.

> `HSYNC_RATE_LIMIT_AUTH=0/minute` disables the token-verification limit — not
> recommended for production. Do not set the other limits to a zero count: that
> refuses every request instead of lifting the limit.

---

## Storage Quota

`HSYNC_MAX_BUCKETS_PER_ACCOUNT` limits how many buckets an account may own, not
how much they hold, so one tenant can still fill the disk. Set a size cap too:

```dotenv
HSYNC_MAX_STORAGE_PER_ACCOUNT=50GB
```

The cap covers all buckets an account owns, and a write by any member counts
against the owner. An upload or delta that would cross it is refused with `403`
(`HSYNC-3006`) and is not retried. A conflict that keeps both versions is
charged for both. The partial files of unfinished resumable uploads are counted,
and removed once untouched for 24 hours; the bytes of an open early-transfer
session are counted too. Buckets owned by an admin are exempt. The total is cached for up to 30 seconds, so
concurrent uploads can go slightly past the cap.

---

## Request Body Limits

The server rejects an HTTP request body larger than
`HSYNC_MAX_REQUEST_BODY_SIZE` bytes with `413`, before parsing it and before
authentication. By default the cap is `HSYNC_MAX_UPLOAD_SIZE` + 64 MiB; set it
lower to tighten the surface, or `0` together with `HSYNC_MAX_UPLOAD_SIZE=0` to
disable it:

```bash
export HSYNC_MAX_REQUEST_BODY_SIZE=2147483648   # 2 GiB hard cap
```

Only `multipart/form-data` bodies carry transfer payloads. Every other body
(JSON metadata, form fields) is held to `HSYNC_MAX_METADATA_REQUEST_BODY_SIZE`
(1 MiB by default), so an unauthenticated caller cannot make a metadata route
accept a huge body. The delta signature batch (`POST …/files/delta/signatures`)
is the exception: it keeps the large cap and its own 50 MB bound.

```bash
export HSYNC_MAX_METADATA_REQUEST_BODY_SIZE=65536   # 64 KiB
```

Each request line and its headers must arrive within 30 seconds of the
connection opening (after the TLS handshake) or of the previous response;
trickling bytes does not extend it, so a client cannot hold sockets open by
sending a header a byte at a time. A late connection is closed without an
answer.

Concurrent transfer bodies (uploads, delta applies and delta signature
batches) are budgeted process-wide and per client IP;
requests over the budget get `503` with `Retry-After`. The tunables are
`HSYNC_MAX_IN_FLIGHT_BODIES` (`64`), `HSYNC_MAX_IN_FLIGHT_BODIES_PER_IP`
(`32`) and `HSYNC_BODY_STALL_TIMEOUT_SECONDS` (`120`).

A delta upload (`POST …/delta/apply`) obeys the same `HSYNC_MAX_UPLOAD_SIZE`
and `HSYNC_MIN_FREE_DISK_SPACE` guards as a full upload. A body that streams
past its declared `size` is rejected with `400`.

---

## WebSocket Hardening

### Connection limits

Defaults are already conservative:

```text
HSYNC_WS_MAX_CONNECTIONS=1000          # global cap
HSYNC_WS_MAX_CONNECTIONS_PER_IP=10     # per-IP cap
```

A connection slot is reserved only **after** the token is accepted, so
unauthenticated sockets cannot exhaust the per-IP allowance. Handshakes still
authenticating draw from a separate pool with the same two caps; past it the
socket is closed with `1013`.

### Heartbeat tuning

```text
HSYNC_WS_HEARTBEAT_INTERVAL=30   # ping every 30s
HSYNC_WS_HEARTBEAT_TIMEOUT=10    # wait 10s for pong
```

A connection is dropped after `HEARTBEAT_INTERVAL + HEARTBEAT_TIMEOUT` (40s by
default) of silence. Raise them for high-latency links; lower them on a LAN
where quick disconnect detection matters.

### Admission and session rules

- A frame larger than 2 MiB is refused before it is buffered.
- A session CID already owned by another account is refused (`4000`), so a
  member cannot evict someone else's session.
- A session authenticated with the previous key (rotation grace) is closed when
  that window lapses.
- A session admitted with a role the account no longer holds is closed.

### Message rate

`HSYNC_RATE_LIMIT_WS_MESSAGES` (default `10/second`) caps the event frames a
connection may submit. Over the budget the server stops reading that connection
until the next frame fits, so events are delayed and none is lost.

---

## Logging & Auditing

### Enable structured logging

JSON logs are easier to parse with log aggregation tools:

```dotenv
HSYNC_LOG_FORMAT=json
HSYNC_LOG_FILE=/project/data/logs/hsync-server.log
```

### What gets logged

- Every HTTP request (client address, method, path, status code)
- File uploads/downloads (bucket, filename, size)
- Authentication failures and rate limit violations (with client IP)
- WebSocket connections and disconnections

Token/secret values (only the key prefix and account id/name), file contents
and request bodies are **never** logged.

### Monitor auth failures

A spike in `401 Unauthorized` may indicate a brute-force attempt. Alert on it in
your log aggregation platform.

---

## Checklist

- [ ] `HSYNC_ADMIN_KEY` is 64 hex chars, generated with `openssl rand -hex 32`
- [ ] `HSYNC_ADMIN_KEY` is stored in `prod.env` (chmod 600), never in version control
- [ ] `HSYNC_EXPOSE_VERSION_HEADERS` is left `false` (default) on the public deployment
- [ ] `HSYNC_ENABLE_DOCS` is `false` on the public deployment
- [ ] Server port 9753 is **not** exposed to the internet
- [ ] Reverse proxy terminates TLS with a valid Let's Encrypt certificate
- [ ] HTTP → HTTPS redirect is configured
- [ ] Firewall only allows ports 22, 80, 443
- [ ] The host data directory is on a dedicated partition
- [ ] File permissions: `prod.env` is 600, the data directory is owned by the configured user
- [ ] Rate limits are configured (not set to 0)
- [ ] `HSYNC_ADMIN_ALLOWED_NETWORKS` lists only your administration networks
- [ ] The web admin console is reached over HTTPS, or `HSYNC_WEBUI_ENABLED=false`
- [ ] `HSYNC_MAX_STORAGE_PER_ACCOUNT` is set on a multi-tenant server
- [ ] WebSocket connection limits are set
- [ ] Structured JSON logging is enabled for production
- [ ] Auth failure alerting is configured in monitoring

## See also

- [Deployment Guide](deployment.md) — Docker Compose, reverse proxy, troubleshooting.
- [Operations Guide](operations.md) — backup, upgrade, monitoring, performance.
- [Reverse Proxy Guide](reverse-proxy.md) — nginx and Traefik configuration.
- [SECURITY.md](../SECURITY.md) — supported versions, vulnerability reporting.

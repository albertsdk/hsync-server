# HSYNC Server — Security Best Practices

This page covers hardening recommendations for production HSYNC Server
deployments. Follow these guidelines to minimize the attack surface and protect
your data.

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
- [WebSocket Hardening](#websocket-hardening)
- [Logging & Auditing](#logging--auditing)
- [Checklist](#checklist)

---

## Account and Key Management

HSYNC authenticates clients with per-account tokens (`hs_<id>_<secret>`), each
with a role and bucket memberships. See
[Roles and Permissions](roles-and-permissions.md) for the full model.

### Generate a strong admin secret

The built-in admin secret (`HSYNC_ADMIN_KEY`) must be exactly 64 lowercase hex
characters:

```bash
openssl rand -hex 32
# → 3f9c2b7a... (64 hex chars)
```

### Rotate keys

Rotate an account's key periodically (e.g., every 90 days) and immediately if a
key is suspected compromised. Rotation is built in and does not require a
server restart:

```bash
sudo hsync-server admin client rotate-key \
  --name ACCOUNT --grace 3600
```

The `--grace` window keeps the old key valid briefly so clients can migrate
without a hard disconnect. It applies only to a key that is still valid: rotating
an already-expired key never revives it, and every connection authenticated with
the previous key (REST and WebSocket) stops working the moment the window lapses.
Disable an account immediately with
`sudo hsync-server admin client disable --name ACCOUNT` to revoke access
outright. On another installation use its invocation instead — see
[Roles and Permissions → Invoke the CLI](roles-and-permissions.md#invoke-the-cli-on-your-installation).

### Never expose tokens or secrets

- Store `HSYNC_ADMIN_KEY` **only** in `prod.env`, never in shell history or
  version control
- Start from the committed `dev.env.example` / `prod.env.example` templates:
  the local `dev.env` / `prod.env` are gitignored, so secrets never enter
  version control
- Use environment variable injection from a secrets manager (Vault, SOPS, etc.)
  in automated deployments

---

## Network Exposure

### Only expose ports 80 and 443

The HSYNC Server itself listens on `127.0.0.1:9753` by default. **Never expose
this port directly to the internet.** Instead:

```text
Internet ──► Reverse Proxy (:443) ──► HSYNC Server (:9753, localhost only)
```

The binary enforces the first half of that rule: binding a routable interface
requires an explicit `HSYNC_HOST` (or `--host`), and a **cleartext** bind there
is refused at startup unless `HSYNC_ALLOW_PLAINTEXT=true` says a TLS-terminating
proxy is the only reachable path. Keep the default loopback bind for a proxy on
the same host; set the opt-in only for a proxy that reaches the server over a
private container network.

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

If your reverse proxy is on a different host, list the proxy's exact IP in
`HSYNC_TRUSTED_PROXIES` (comma-separated; CIDR ranges are not expanded). The
server then reads `X-Forwarded-For` and uses the **rightmost hop that is not
itself a trusted proxy** — the address your proxy appended — so a client cannot
spoof its IP by sending a forged header prefix:

```dotenv
HSYNC_TRUSTED_PROXIES=10.0.0.5,10.0.0.6
```

Keep every proxy in the chain in the list. With a single proxy, prefer
overwriting the header (`proxy_set_header X-Forwarded-For $remote_addr`) as
defence in depth.

### Restrict the admin token to your network

An admin token can create accounts and delete buckets. If it leaks, any address
on the internet could use it. Accept it only from the networks you administer
from:

```dotenv
HSYNC_ADMIN_ALLOWED_NETWORKS=10.0.0.0/8,192.168.1.0/24
```

From any other address, an admin token gets `403` on the REST API and close
code `4003` on the WebSocket. `client` tokens are unaffected. Behind a reverse
proxy, the address checked is the one resolved through `HSYNC_TRUSTED_PROXIES`.

---

## Information Disclosure

An unauthenticated caller should learn as little as possible about the build it
is talking to: the exact version is what lets an automated scan pick a matching
CVE. Everything that identifies the server is therefore off by default.

### Version headers are opt-in

`X-Server-Version` and `X-Protocol-Version` are **not** sent unless
`HSYNC_EXPOSE_VERSION_HEADERS=true`. Protocol enforcement is unaffected: a client
announcing an incompatible `X-Protocol-Version` still receives `426`, and that
body echoes only the caller's own value (the server's version goes to the log).

### API documentation is off by default

`/docs`, `/redoc` and `/openapi.json` exist only with `HSYNC_ENABLE_DOCS=true`.
Starting the server with the docs enabled on a non-loopback bind logs a warning:
Swagger UI and the OpenAPI schema map the entire API, including every parameter
name, for anyone who reaches them.

### No framework fingerprint

The server does not emit `Server: uvicorn`. An unmapped path or a wrong method
answers `{"error": "Not Found"}` / `{"error": "Method Not Allowed"}` instead of
the framework's `{"detail": ...}` shape, and a validation error keeps its
field-level detail in the log only, so a probe cannot map the request schema.

### Hide the proxy's own banner too

The reverse proxy is the only remaining component that advertises a version; the
configuration that strips it lives in
[Reverse Proxy → Nginx](reverse-proxy.md#nginx) (single source of truth for
proxy directives).

> Obscurity is hygiene, not a security control. TLS, per-account tokens, rate
> limits and prompt upgrades are what actually protect the deployment; this
> section only removes the free reconnaissance.

---

## TLS Configuration

### Always use HTTPS in production

The built-in SSL support (`HSYNC_SSL_ENABLED`) generates a persistent
self-signed certificate suitable for a **trusted private LAN**, but not for
exposing the server directly to the Internet. For an Internet-facing production
deployment:

- Use a reverse proxy (nginx, Caddy, Traefik) with Let's Encrypt
- Redirect all HTTP traffic to HTTPS
- Set HSTS headers in your reverse proxy config

Example nginx HSTS header:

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

- **Server certificates**: Always use a valid CA-signed certificate (Let's
  Encrypt is free and automated). Self-signed certs require `--ca-cert` or
  `--insecure` on every client, which is error-prone and insecure.
- **Client authentication**: HSYNC uses account-token Bearer tokens, not client
  certificates. The token is only sent over HTTPS — the client refuses to
  send it over plain HTTP.

---

## Filesystem Permissions

### Docker data directory

`./docker.sh` and the Compose template run the container under the invoking
user's UID/GID (`HSYNC_UID`/`HSYNC_GID`) and keep all persistent state in one
host data directory (`hsync-data/{buckets,state,certs}` by default). Because
the container runs as that same user, the bind-mounted directories are writable
without any manual `chown`. If you point a custom bind mount at directories
owned differently, make them writable by the configured user yourself.

### Restrict access to environment files

```bash
chmod 600 prod.env dev.env
```

These files contain the admin secret and other secrets. Only the user running the
server should be able to read them.

### Isolate bucket storage

Place the data directory on a dedicated partition. This prevents the server
from filling up the root filesystem and causing system-wide issues:

```bash
# Example: mount a dedicated volume at /data/hsync
sudo mkdir -p /data/hsync/buckets /data/hsync/state
export HSYNC_BUCKETS=/data/hsync/buckets
export HSYNC_STATE_DIR=/data/hsync/state
```

---

## Rate Limiting

Rate limits protect the server from abuse and accidental overload. Defaults are
reasonable for most deployments, but adjust them based on your workload:

| Variable | Default | When to increase |
|----------|---------|-----------------|
| `HSYNC_RATE_LIMIT_UPLOAD` | 200/min | Many clients uploading simultaneously |
| `HSYNC_RATE_LIMIT_DOWNLOAD` | 1000/min | High-traffic read-heavy workloads |
| `HSYNC_RATE_LIMIT_WS_MESSAGES` | 10/sec | High-frequency file change events |
| `HSYNC_RATE_LIMIT_AUTH` | 30/min | Many clients sharing one public address (NAT) that reconnect at the same moment |

Limits are counted per client network: an IPv4 address, or a whole IPv6 `/64`.
Every IPv6 host gets a `/64`, so counting single IPv6 addresses would let one
caller rotate through addresses and never hit a limit. For the same reason, the
`/64`s of one IPv6 `/48` share an aggregate token-verification budget of 16
times `HSYNC_RATE_LIMIT_AUTH`.

`HSYNC_RATE_LIMIT_AUTH` counts failed token verifications: a malformed token,
an unknown account or a wrong secret. A valid token costs nothing, so connected
clients are unaffected, even when they share a network (a NAT, an IPv6 `/64`)
with a device that probes tokens. Once a network has spent its budget, its
further failures are answered with `429` over REST and a `1013` close over
WebSocket until the budget refills, which slows any guessing down; a valid
token is still accepted.

The `/health?size=` throughput probe is limited to 10 per minute per client
network. A client sends it only at start-up and after a reconnect.

> Setting any limit to `0` disables it entirely — not recommended for production.

---

## Storage Quota

`HSYNC_MAX_BUCKETS_PER_ACCOUNT` limits how many buckets an account may own. It
does not limit how much the buckets hold, so one tenant can still fill the disk
for everyone. Set a size cap as well:

```dotenv
HSYNC_MAX_STORAGE_PER_ACCOUNT=50GB
```

The cap covers the total size of all buckets an account owns. A write by any
member counts against the owner. An upload or delta that would cross the cap is
refused with `403` (`HSYNC-3006`) and is not retried. A conflict that keeps
both versions is charged for both. Unfinished resumable uploads are not
counted. Buckets owned by an admin are exempt. The total is cached for up to 30 seconds, so concurrent uploads can
go slightly past the cap.

Two shared budgets also prevent one tenant from starving the others:

- The file-history budget prunes the largest bucket's oldest entries first.
- The delta-download token store gives each account at most a fraction of its
  slots and staging space. Past that share, the client falls back to a full
  download.

---

## Request Body Limits

The server rejects an HTTP request body larger than `HSYNC_MAX_REQUEST_BODY_SIZE`
bytes **before** it parses or buffers it, and before authentication runs, so an
oversized body can never fill disk or memory first (HTTP `413`). By default the
cap is derived from the upload limit (`HSYNC_MAX_UPLOAD_SIZE` + 64 MiB
headroom); set it explicitly to a smaller value to tighten the surface, or to
`0` together with `HSYNC_MAX_UPLOAD_SIZE=0` to disable it entirely:

```bash
export HSYNC_MAX_REQUEST_BODY_SIZE=2147483648   # 2 GiB hard cap
```

Only a `multipart/form-data` body carries a transfer payload. Every other body
(JSON metadata, form fields) is held to the much smaller
`HSYNC_MAX_METADATA_REQUEST_BODY_SIZE` (1 MiB by default), so an unauthenticated
caller cannot make a metadata route spool a multi-gigabyte body. The delta
signature batch (`POST …/files/delta/signatures`) is the exception: it is JSON
but carries its own 50 MB bound, so it keeps the large cap:

```bash
export HSYNC_MAX_METADATA_REQUEST_BODY_SIZE=65536   # 64 KiB
```

The number of transfer bodies received at once is budgeted too, process-wide and
per client IP. Requests over the budget are answered `503` with `Retry-After`
instead of queueing unbounded work:

```bash
export HSYNC_MAX_IN_FLIGHT_BODIES=64
export HSYNC_MAX_IN_FLIGHT_BODIES_PER_IP=32
export HSYNC_BODY_STALL_TIMEOUT_SECONDS=120
```

A delta upload (`POST …/delta/apply`) rebuilds a file on disk, so it is bound by
the same `HSYNC_MAX_UPLOAD_SIZE` and `HSYNC_MIN_FREE_DISK_SPACE` guards as a full
upload — an oversized delta result is rejected instead of written, and the
free-space reserve is re-checked once the literal payload is staged.

An upload never publishes more bytes than it declared: a body that keeps
streaming past the declared `size` is rejected with `400`.

---

## WebSocket Hardening

### Connection limits

Prevent a single misbehaving client from exhausting server resources:

```text
# Defaults are already conservative
HSYNC_WS_MAX_CONNECTIONS=1000          # global cap
HSYNC_WS_MAX_CONNECTIONS_PER_IP=10     # per-IP cap
```

### Heartbeat tuning

Shorter heartbeats detect dead connections faster but increase overhead:

```text
HSYNC_WS_HEARTBEAT_INTERVAL=30   # ping every 30s
HSYNC_WS_HEARTBEAT_TIMEOUT=10    # wait 10s for pong
```

A connection is dropped after `HEARTBEAT_INTERVAL + HEARTBEAT_TIMEOUT` (40s
by default) of silence. Increase these values for high-latency satellite links;
decrease them for LAN deployments where quick disconnect detection matters.

### Admission and session rules

- A connection slot is reserved only **after** the token is accepted, so
  unauthenticated sockets cannot exhaust the per-IP allowance. Handshakes still
  authenticating draw from a separate pool with the same two caps; past it the
  socket is closed with `1013`.
- A WebSocket frame larger than 2 MiB is refused by the transport before it is
  buffered.
- A session CID already owned by another account is refused (`4000`): a member
  cannot evict someone else's session by reusing its CID.
- The message budget is consumed **before** the frame is parsed, and frame
  bodies are never logged, so malformed frames cost neither unbounded parsing
  nor log volume.
- A session authenticated with the previous key (rotation grace) is closed when
  that window lapses, not only at the next rotation.

### Message rate

`HSYNC_RATE_LIMIT_WS_MESSAGES` (default `10/second`) caps the event frames a
connection may submit; per-connection excess is dropped rather than queued.

---

## Logging & Auditing

### Enable structured logging

JSON-formatted logs are easier to parse with log aggregation tools:

```dotenv
HSYNC_LOG_FORMAT=json
HSYNC_LOG_FILE=/project/logs/hsync-server.log
```

### What gets logged

- Every HTTP request (method, path, status code, duration, client IP)
- File uploads/downloads (bucket, filename, size)
- Authentication failures (with client IP)
- Rate limit violations (with client IP)
- WebSocket connections and disconnections

### What does NOT get logged

- Token/secret values (only the key prefix and account id/name are logged)
- File contents
- Request bodies

### Monitor auth failures

A spike in authentication failures (`401 Unauthorized`) may indicate a brute
force attempt. Set up an alert on your log aggregation platform for this
pattern.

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
- [ ] `HSYNC_MAX_STORAGE_PER_ACCOUNT` is set on a multi-tenant server
- [ ] WebSocket connection limits are set
- [ ] Structured JSON logging is enabled for production
- [ ] Auth failure alerting is configured in monitoring

## See also

- [Deployment Guide](deployment.md) — Docker Compose, reverse proxy, troubleshooting.
- [Operations Guide](operations.md) — backup, upgrade, monitoring, performance.
- [Reverse Proxy Guide](reverse-proxy.md) — nginx and Traefik configuration.
- [SECURITY.md](../SECURITY.md) — supported versions, vulnerability reporting.

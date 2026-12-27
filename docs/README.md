# HSYNC Server — Documentation

The HSYNC Server is the central hub for Server Mode real-time sync. It stores
files in per-bucket directories, exposes a REST API, and pushes change events
to connected clients over WebSocket.

## System Requirements

| Resource | Minimum | Recommended |
|----------|---------|-------------|
| CPU | 1 core (x86_64 or arm64) | 2 cores |
| RAM | 256 MB | 1 GB |
| Disk | 1 GB free, plus your files | SSD, with 10% free above your expected storage |
| OS | <img src="assets/os/linux.svg" alt="Linux" width="16" height="16"> Linux (kernel ≥ 4.15), <img src="assets/os/apple.svg" alt="macOS" width="16" height="16"> macOS, or <img src="assets/os/windows.svg" alt="Windows" width="16" height="16"> Windows (WSL2) | |

File bytes live as plain files under the buckets directory. Versions,
tombstones, accounts and membership live in SQLite databases under the state
directory (`<state_dir>/server/<bucket>.db` per bucket, plus `_auth.db`). Back
up both directories together. For sizing and limits, see
[Operations → Performance and Limits](operations.md#performance-and-limits).

## Start here

Pick the step that matches where you are.

### 1. Choose your server

Follow one installation method end to end, from simplest to most involved:

- [Installer script](getting-started-script.md): `install.sh` via `curl`.
  **Best for a host with Docker, least setup.**
- [Docker / Compose](getting-started-docker.md): manual Compose or
  `docker run`. **Best if you manage containers.**
- [Debian/Ubuntu package](getting-started-deb.md): a `.deb` with a systemd
  unit. **Best for Debian/Ubuntu without Docker.**
- [RPM package](getting-started-rpm.md): a `.rpm` with a systemd unit.
  **Best for RHEL/Rocky/Alma/Fedora without Docker.**
- [From source](getting-started-source.md): `run.sh` / Poetry, or a standalone
  binary. **Best for development.**
- [PyPI package](getting-started-pypi.md): `pipx install hsync-server` with
  Python 3.12–3.14. **Best if you already manage Python environments.**

The [Getting Started](getting-started.md) chooser compares them.

### 2. Connect your clients

Each client authenticates with an account token (`hs_<id>_<secret>`) in
`HSYNC_API_KEY`. Your installation guide shows how to create the account and
the bucket and grant access; the full command reference is in
[Roles and Permissions](roles-and-permissions.md#cli-tools).

### 3. Administrate and operate

| Task | Guide |
| --- | --- |
| Administer from a browser | [Web Admin Console](web-console.md) |
| Backup, restore, upgrade, monitoring | [Operations Guide](operations.md) |
| Roles, permissions, keys, bucket membership | [Roles and Permissions](roles-and-permissions.md) |
| Public Internet production | [Deployment Guide](deployment.md) |
| Reverse proxy examples (nginx/Traefik) | [Reverse Proxy Guide](reverse-proxy.md) |
| Security hardening checklist | [Security Best Practices](security-best-practices.md) |
| Troubleshooting and FAQ | [FAQ](faq.md) |

### 4. Reference & internals

| Document | What it covers |
| -------- | -------------- |
| [api.md](api.md) | REST + WebSocket contract: endpoints, payloads, error codes. |
| [authentication.md](authentication.md) | Account tokens and the auth flow. |
| [sync-flow.md](sync-flow.md) | How a change reaches every device. |
| [delta-transfer.md](delta-transfer.md) | Rsync-style block sync protocol. |
| [log-labels.md](log-labels.md) | Every action label the server writes to its logs. |
| [internal/architecture.md](internal/architecture.md) | Server internals. |
| [internal/developer.md](internal/developer.md) | Contributors: module structure. |
| [internal/testing.md](internal/testing.md) | Contributors: test suite. |

## Environment Variables

The server is configured through `HSYNC_*` environment variables.
Copy [`dev.env.example`](../dev.env.example) or
[`prod.env.example`](../prod.env.example) to `dev.env` / `prod.env` and
customize it. Most settings can also be changed from the
[web admin console](web-console.md#change-settings), which stores them in
`<state_dir>/settings.json`; a variable set in the environment or the env-file
always wins over it.

| Variable | Default | Description |
|----------|---------|-------------|
| `HSYNC_PORT` | `9753` | Server listen port. Clients connect over `https://` only; the packaged unit allows `443` without root |
| `HSYNC_HOST` | `127.0.0.1` | Bind address. Loopback by default (this host only); set `0.0.0.0` to serve the network |
| `HSYNC_ALLOW_PLAINTEXT` | `false` | Allow HTTP/WS without TLS on a non-loopback bind (refused otherwise); enable it only when a TLS-terminating reverse proxy is the only reachable path |
| `HSYNC_LOG_LEVEL` | `info` | Log level: `debug`, `info`, `warning`, `error`, `critical` |
| `HSYNC_TZ` | `UTC` | Timezone (IANA format, e.g. `Europe/Rome`) used to render log timestamps |
| `HSYNC_BUCKETS` | `<repo>/buckets` in a source checkout, otherwise `./buckets` | Directory for bucket data storage (relative values are resolved against the process CWD) |
| `HSYNC_STATE_DIR` | `<repo>/state` in a source checkout, otherwise `./state` | Directory for the per-bucket state DBs and the global auth DB |
| `HSYNC_ADMIN_KEY` | *(optional)* | Built-in admin secret (64 hex). If unset, the server generates a one-time admin token: printed to stderr on a terminal, otherwise written to `<state_dir>/builtin_admin_token` (mode 0600). |
| `HSYNC_MAX_UPLOAD_SIZE` | `10737418240` (10 GiB) | Maximum upload size in bytes (`0` = unlimited, which also disables the request-body cap below unless it is set explicitly; the transfer budgets and the stall deadline still apply) |
| `HSYNC_MAX_REQUEST_BODY_SIZE` | `0` (auto) | Hard cap in bytes on any HTTP request body, enforced before it is buffered. `0` derives `HSYNC_MAX_UPLOAD_SIZE` + 64 MiB |
| `HSYNC_MAX_METADATA_REQUEST_BODY_SIZE` | `1048576` (1 MiB) | Cap on a request body that is **not** a multipart transfer (JSON metadata, form fields), enforced before buffering. The delta signature batch (`POST …/files/delta/signatures`) keeps the large cap and its own 50 MB bound (`0` = use `HSYNC_MAX_REQUEST_BODY_SIZE`) |
| `HSYNC_MAX_IN_FLIGHT_BODIES` | `64` | Concurrent transfer bodies (multipart uploads and delta signature batches) received by the process; excess requests get `503` (`0` = unlimited) |
| `HSYNC_MAX_IN_FLIGHT_BODIES_PER_IP` | `32` | Per-client-IP share of the transfer budget (`0` = unlimited) |
| `HSYNC_MAX_CONCURRENT_DOWNLOADS` | `64` | Concurrent download streams; each pins a descriptor and a reader (`0` = unlimited) |
| `HSYNC_BODY_STALL_TIMEOUT_SECONDS` | `120` | Seconds without a body byte before a receive is abandoned with `408` (`0` disables the deadline) |
| `HSYNC_MAX_BUCKETS_PER_ACCOUNT` | `100` | Maximum buckets a single account may own (`0` = unlimited); exceeded → `403` on `POST /buckets` and on an upload that would create a new bucket |
| `HSYNC_MAX_STORAGE_PER_ACCOUNT` | `0` | Total size the buckets one account owns may hold, as a size with a unit (`50GB`; `0` = unlimited). An upload or delta that would cross it is refused with `403`. Admin-owned buckets are exempt |
| `HSYNC_MIN_FREE_DISK_SPACE` | `500MB` | Minimum free disk before rejecting uploads, as a size with an explicit unit (`500MB`, `2GB`; a bare number is rejected; `0` = disabled) |
| `HSYNC_CORS_ENABLED` | `false` | Enable CORS headers (requires a non-empty `HSYNC_CORS_ORIGINS`) |
| `HSYNC_CORS_ORIGINS` | — | Explicit allowed CORS origins, comma-separated, each `<scheme>://<host>[:<port>]` in lowercase without a path or trailing slash (`https://app.example.com`); `*` is refused; required when CORS is enabled |
| `HSYNC_RATE_LIMIT_DEFAULT` | `500/minute` | Default rate limit per client network (IPv4 address or IPv6 `/64`). In this and the other request and message limits the count must be 1 or more |
| `HSYNC_RATE_LIMIT_UPLOAD` | `200/minute` | Upload endpoint rate limit |
| `HSYNC_RATE_LIMIT_DOWNLOAD` | `1000/minute` | Download endpoint rate limit |
| `HSYNC_RATE_LIMIT_ADMIN` | `20/minute` | Requests per client address to each admin endpoint, web console included |
| `HSYNC_RATE_LIMIT_WS_MESSAGES` | `10/second` | WebSocket message rate limit |
| `HSYNC_RATE_LIMIT_AUTH` | `30/minute` | Failed token verifications per client network (IPv4 address or IPv6 `/64`), over REST and WebSocket. All the `/64`s of one IPv6 `/48` share at most 16 times this budget. A valid token costs nothing and is never refused; once the budget is spent, further failures get `429` with `Retry-After` over REST and close `1013` over WebSocket until it refills (`0/minute` = unlimited) |
| `HSYNC_RATE_LIMIT_BUCKET_PROBE` | `10/hour` | Bucket names an account may be refused because another account holds them (`POST /buckets` or an upload). Past it, every bucket creation from the account gets `429` `HSYNC-1012` until the budget refills, so the answers no longer tell taken names from free ones; its own buckets keep working (`0/hour` = unlimited) |
| `HSYNC_ADMIN_ALLOWED_NETWORKS` | — | Comma-separated CIDR networks (`10.0.0.0/8,::1/128`) from which an admin token is accepted; elsewhere it gets `403` (REST) or close `4003` (WebSocket). Empty = every network. The same list bounds the web admin console, which answers only to loopback when it is empty |
| `HSYNC_TRUSTED_PROXIES` | `127.0.0.1,::1` | Comma-separated reverse-proxy IPs; `X-Forwarded-For` is read only from these peers and uses the rightmost untrusted hop. The default trusts a proxy on the same host; set it empty when nothing on the host forwards requests, so a loopback peer is never taken for another address |
| `HSYNC_WS_HEARTBEAT_INTERVAL` | `30` | WebSocket heartbeat interval (seconds) |
| `HSYNC_WS_HEARTBEAT_TIMEOUT` | `10` | WebSocket heartbeat timeout (seconds) |
| `HSYNC_WS_AUTH_TIMEOUT` | `10` | WebSocket authentication timeout (seconds) |
| `HSYNC_WS_MAX_CONNECTIONS` | `1000` | Maximum total WebSocket connections |
| `HSYNC_WS_MAX_CONNECTIONS_PER_IP` | `10` | Maximum WebSocket connections per client network (IPv4 address or IPv6 `/64`). The same two caps also bound handshakes still authenticating (close `1013`) |
| `HSYNC_TOMBSTONE_TTL_DAYS` | `90` | Deletion marker retention (days; `0` = forever). Markers only; not a recycle bin |
| `HSYNC_HISTORY_RETENTION_DAYS` | `7` | Days the content of replaced and deleted files is kept for a restore (`0` = keep none, and remove what is stored). See [Preserved versions](operations.md#preserved-versions-history) |
| `HSYNC_SSL_ENABLED` | `false` (app default) | Enable HTTPS/WSS with auto-generated self-signed certs. The shipped `dev.env.example` and `prod.env.example` set it to `true` |
| `HSYNC_SSL_CERTFILE` | — | Custom SSL certificate path (auto-generated if not set) |
| `HSYNC_SSL_KEYFILE` | — | Custom SSL private key path (auto-generated if not set) |
| `HSYNC_SSL_CERT_DIR` | `<repo>/certs` in a source checkout, otherwise `./certs` | Directory for auto-generated certificates |
| `HSYNC_LOG_FILE` | — | Path to log file (enables file logging) |
| `HSYNC_LOG_FORMAT` | `text` | Log format: `text` or `json` |
| `HSYNC_LOG_ROTATION` | `10 MB` | Log rotation threshold |
| `HSYNC_LOG_RETENTION` | `7 days` | Log retention period |
| `HSYNC_LOG_COMPRESSION` | `xz` | Compression for rotated logs |
| `HSYNC_COMPRESSION_ENABLED` | `true` | Enable zstd compression for file transfers |
| `HSYNC_DELTA_ENABLED` | `true` | Enable rsync-style delta transfer endpoints |
| `HSYNC_DELTA_TOKEN_TTL` | `300` | Seconds a literal-payload download token stays valid |
| `HSYNC_RATE_LIMIT_DELTA` | `100/minute` | Rate limit for delta transfer endpoints |
| `HSYNC_RATE_LIMIT_STREAM` | `1200/minute` | Rate limit for early-transfer session endpoints (each request carries up to 16 MiB) |
| `HSYNC_RELOAD` | `false` | Enable uvicorn auto-reload (development only) |
| `HSYNC_ENABLE_DOCS` | `false` (app default) | Expose `/docs` (Swagger UI) and `/redoc`. Set it to `true` in your env-file to browse the API interactively (`prod.env.example` leaves it off) |
| `HSYNC_WEBUI_ENABLED` | `true` | Serve the web admin console under `/admin/` and its session endpoints. It answers only to `HSYNC_ADMIN_ALLOWED_NETWORKS`, or to loopback when that list is empty |
| `HSYNC_EXPOSE_VERSION_HEADERS` | `false` | Advertise `X-Server-Version`/`X-Protocol-Version` on responses. Off by default so an unauthenticated caller cannot read the exact build |
| `HSYNC_UPDATE_CHECK` | `false` | Look up the newest hsync-server release on GitHub at startup and every 24 hours, for the console's dashboard. Off by default because each check shows the server's address to github.com; the console's **Check now** works either way ([web console](web-console.md#release-check)) |

> **Packaged installs**: the frozen binary of the `.deb`/`.rpm` loads
> `/etc/hsync-server/hsync-server.conf` at startup (the same file the systemd
> unit injects), so `sudo hsync-server` and `sudo hsync-server admin …` behave
> exactly like the service. An explicit `--env-file` replaces that conffile, and
> variables already exported win over both.

> **Note**: The built-in TLS (`HSYNC_SSL_ENABLED`) uses a persistent
> self-signed certificate, suitable for a trusted private LAN. For a server
> reachable from the Internet, use a [reverse proxy](reverse-proxy.md).

## Upgrade

See [Operations → Upgrade Guide](operations.md#upgrade-guide).

## Client usage examples

See the [client examples](https://github.com/albertsdk/hsync-client/blob/main/docs/examples.md).

## Associated Ecosystem Components

> The other HSYNC ecosystem components are listed in the
> [project README](../README.md#associated-ecosystem-components).

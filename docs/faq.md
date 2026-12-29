# Frequently Asked Questions (Server)

Short answers about running the HSYNC server; each links to the guide that has
the detail.

## General

### Why run an HSYNC server instead of another sync backend?

- **Files on disk.** Synced bytes are plain files in per-bucket directories;
  versions, tombstones and accounts live in SQLite in the state directory. Back
  up both together.
- **Run it anywhere.** A multi-arch container image (`amd64`/`arm64`) via the
  [installer script](getting-started-script.md) or
  [Docker](getting-started-docker.md), a
  [Debian package](getting-started-deb.md), or [source](getting-started-source.md).
- **Real-time.** Change events reach every connected client as soon as a file
  is uploaded. See [Sync Flow](sync-flow.md).
- **Resilient.** Uploads are resumable, and tombstones stop offline peers from
  resurrecting deleted files. See [API → Files](api.md#files) and
  [API → Tombstones](api.md#tombstones).
- **Shared hub.** It serves the CLI, desktop and Android clients. The desktop
  GUI and Android app are still under development; the CLI is the
  production-ready client today.

### Do I need to run a server at all?

Only for remote or cross-network sync. Devices on the same network can use the
client's serverless
[p2p mode](https://github.com/albertsdk/hsync-client/blob/main/docs/p2p-mode.md).

## Deployment & Configuration

### How do I configure the server?

With `HSYNC_*` environment variables. See the
[Environment Variables table](README.md#environment-variables).

### What port does the server use?

`9753` by default (`HSYNC_PORT`). It binds to `127.0.0.1` (`HSYNC_HOST`), so
only this host can connect. Set `HSYNC_HOST=0.0.0.0` to accept other machines,
with TLS enabled or with `HSYNC_ALLOW_PLAINTEXT=true` when a TLS-terminating
proxy is the only reachable path (a cleartext bind on a routable interface is
refused otherwise). See [Getting Started](getting-started.md).

### Can I put the server behind a reverse proxy?

Yes. Terminate TLS at the proxy and forward to the server; clients connect to
the proxy's `https://` URL. See [Reverse Proxy](reverse-proxy.md) and
[Deployment](deployment.md).

### Where are my files stored?

Files are under the buckets directory (`/project/data/buckets` in the container),
one sub-directory per bucket. Versions and deletion markers are in
`HSYNC_STATE_DIR` (`/project/data/state/server/`). Back up both; see
[Operations → Backup and Restore](operations.md#backup-and-restore).

Clients using `--deletion-policy keep` (additive backup) leave removed files on
the server, and copying the buckets directory captures all of it. See the
[client backup examples](https://github.com/albertsdk/hsync-client/blob/main/docs/examples-server.md#13-push-only-backup-to-a-remote-server).

## Security

### How is access controlled?

Authenticated endpoints require an `Authorization: Bearer hs_<id>_<secret>`
account token. An account is an `admin` or a `client`; a `client` can only
access buckets it owns or is a member of. See
[Roles and Permissions](roles-and-permissions.md) and
[Authentication](authentication.md).

### Is communication encrypted?

Yes, in one of two modes:

- **Reverse proxy** (recommended for the Internet): a TLS-terminating proxy
  (nginx, Caddy, Traefik) serves `https://`/`wss://` and forwards to the
  server; keep `HSYNC_SSL_ENABLED=false`.
- **Built-in TLS** (trusted private LAN): enable `HSYNC_SSL_ENABLED`. The
  persistent self-signed certificate keeps a stable fingerprint across
  restarts. Do not expose it directly to the Internet.

Clients always connect with `https://` / `wss://` and refuse to send API keys
over plain HTTP. See
[Security Best Practices → TLS Configuration](security-best-practices.md#tls-configuration).

### How does the server protect against abuse?

Per-IP rate limits, configurable through environment variables. See the
[Environment Variables table](README.md#environment-variables).

## Sync Behavior

### What happens when two clients change the same file?

The server accepts the causally-dominant content, keeps the loser of a true
concurrent divergence as a `_conflicted_copy_` sibling, and rejects stale
ancestors. It then broadcasts the event. See [Sync Flow](sync-flow.md).

### How are deletions handled across offline clients?

Through **tombstones**: deletion markers that let peers offline at deletion
time avoid resurrecting files. See [API → Tombstones](api.md#tombstones).

### Does the server protect against mass deletion?

No. The mass-deletion guard is in the **client**. The server applies every
deletion an authenticated client requests: a client started with
`--no-mass-delete-guard`, or anyone holding the account token, can empty a
bucket. Protect yourself with:

- **Token hygiene**: rotate any token that may have leaked.
- **Backups or filesystem snapshots** of the data directories, to roll a bucket
  back. See [Operations → Backup and Restore](operations.md#backup-and-restore).

For the client-side guard, see the
[client mass-deletion safety guard](https://github.com/albertsdk/hsync-client/blob/main/docs/configuration.md#mass-deletion-guard).

### What happens if a client disconnects mid-upload?

Uploads are resumable: the client queries the current offset and continues. See
[API → Files](api.md#files).

### Can clients transfer a file that is still being written?

Yes. The server needs no setting: enable
[early transfer](https://github.com/albertsdk/hsync-client/blob/main/docs/configuration.md#early-transfer-of-large-files)
on each client that should send or receive early. Until the file is complete and
its checksum is verified, it is not listed or downloadable as a normal file; if
the sender gives up, the partial copy is deleted. See
[API → Early-Transfer Sessions](api.md#early-transfer-sessions).

### How do clients keep clocks aligned?

Clients use the `/api/v1/time` endpoint to correct clock skew. See
[API → Monitoring & Sync](api.md#monitoring--sync).

### How do I publish read-only data?

Run the client on the read-only device with `--sync-direction download-only`.
The account still needs read access to the bucket (an account token with
membership). See the
[client read-only mirror example](https://github.com/albertsdk/hsync-client/blob/main/docs/examples-server.md#14-read-only-mirror-from-the-server).

## Operations

### How do I monitor the server?

`GET /health` returns an empty `200 OK` (unauthenticated); `GET /metrics`
exposes Prometheus metrics to admin tokens. See
[API → Monitoring & Sync](api.md#monitoring--sync) and
[Operations](operations.md).

### How do I manage buckets?

With the REST API ([API → Buckets](api.md#buckets)) or the local admin CLI
(`sudo hsync-server admin bucket create/list/delete …` on a package). See
[Roles and Permissions → CLI Tools](roles-and-permissions.md#cli-tools).

### How do I pin a specific server version?

Use a version tag instead of `latest`, e.g.
`ghcr.io/albertsdk/hsync-server:v1.0.0`. See
[Getting Started](getting-started.md).

### How do I rotate the TLS certificate?

Behind a reverse proxy, rotation is the proxy's job (`certbot renew` +
`systemctl reload nginx`, or automatic ACME); nothing changes on the HSYNC
side.

With the built-in self-signed TLS the certificate is pinned, so the order
matters: give clients both fingerprints, run
`sudo hsync-server admin tls rotate`, **restart the service** (there is no hot
reload), then verify the served certificate with
`hsync trust server fingerprint HOST` before retiring the old pin. See
[Operations → Certificate rotation](operations.md#certificate-rotation).

## Troubleshooting

### Installer fails with "open .../.env: permission denied"

```text
open /home/USER/.local/share/hsync-server/.env: permission denied
```

The snap-packaged `docker` cannot read hidden paths under `$HOME`, and the
default install directory `~/.local/share/hsync-server` is hidden. Install
Docker Engine instead of the snap, or use a non-hidden `--install-dir`. See
[Getting Started — Docker installed as a snap](getting-started-script.md#docker-installed-as-a-snap).

### Installer fails with "required command not found: docker"

```text
Error: required command not found: docker
```

The installer needs Docker Engine (or Docker Desktop) and the Compose v2 plugin.
It never installs Docker itself: it prints the install commands for your
platform and stops without writing anything.

Install Docker, start the daemon (`sudo systemctl enable --now docker`), add
your user to the `docker` group (`sudo usermod -aG docker "$USER"`, then log
out and back in), and re-run the same command. If the failure is
`Error: Docker Compose v2 is required`, the Compose v2 plugin is missing;
Docker Compose v1 (`docker-compose`) is not supported.

Prefer not to run Docker? Use the [Debian package](getting-started-deb.md) or
[run from source](getting-started-source.md). See also
[Getting Started — Prerequisites](getting-started-script.md#prerequisites).

### Installer fails with "required command not found: cosign"

```text
Error: required command not found: cosign
```

The installer verifies the image's Sigstore signature, which needs `cosign`. It
prints the install command for your platform and stops **before writing any
file**.

Install the latest `cosign` and re-run the same command. Releases are signed
with cosign v3 bundles, so a v2 binary reports that the image has no signature.
See [Getting Started — Install cosign](getting-started-script.md#install-cosign).

To skip the check (the image is then trusted on the registry reference alone),
forward `--no-verify` through the pipe:

```bash
curl -fsSL https://github.com/albertsdk/hsync-server/releases/latest/download/install.sh \
  | bash -s -- --no-verify
```

### The admin CLI reports no accounts, or bucket create fails with a foreign key

Symptoms: `admin client list` prints `(no accounts …)`, `admin bucket list`
prints `(no buckets …)`, or `admin bucket create` ends with
`FOREIGN KEY constraint failed`.

Cause: on a packaged install the conffile is root-only, so a command run
**without `sudo`** reads a different data tree. Compare the two:

```bash
sudo hsync-server admin client list
hsync-server admin client list
sudo ls -l /var/lib/hsync-server/state/server/
```

Fix: run the command with `sudo`:

```bash
sudo hsync-server admin client add --name CLIENT_NAME --role client
```

Then delete the stray `state/` and `buckets/` directories the unprivileged runs
created where you launched them (`ls -d state buckets` first; they hold no
data).

### Uploads fail with "Permission denied" inside a bucket

The server logs `[Errno 13] Permission denied: '/var/lib/hsync-server/buckets/BUCKET'`
and answers `500`.

Cause: the bucket directory is owned by `root`, so the service user cannot
write in it. This happens only for a directory created outside
`hsync-server admin bucket create` (by hand or by another tool running as
root).

Fix, without stopping the service:

```bash
sudo chown -R _hsync-server:_hsync-server \
  /var/lib/hsync-server/buckets/BUCKET
```

### Server won't start

**"Address already in use" on port 9753:**
```bash
sudo lsof -i :9753
# or
sudo ss -tlnp | grep 9753
```
Stop the conflicting process or change `HSYNC_PORT`.

**Container exits immediately:**
```bash
docker logs hsync-server
```
Common causes:
- `HSYNC_ADMIN_KEY` malformed: it must be exactly 64 lowercase hex characters
  (`openssl rand -hex 32`). If unset, the server generates a one-time admin
  token (stderr on a TTY, otherwise `<state_dir>/builtin_admin_token`, mode
  0600).
- Data directory permissions: the container runs as `HSYNC_UID`/`HSYNC_GID`
  (default: the invoking user) and must be able to write to the bind-mounted
  data directory.

### Clients cannot connect

**Connection refused:**
```bash
curl --insecure https://localhost:9753/health
sudo ufw status
sudo ufw allow 9753/tcp
```

**TLS/SSL errors:**
- Behind a reverse proxy, check that the proxy is running and its certificate
  is valid.
- With a self-signed certificate, clients need `--ca-cert <file>` or
  `--insecure`. See
  [Server Connection Options](https://github.com/albertsdk/hsync-client/blob/main/docs/configuration-server.md#server-connection-options).

**"401 Unauthorized" or "403 Forbidden":**
- Check that the client sends `Authorization: Bearer <token>` and that the
  account token is valid, active and not expired.
- `403` means the account is authenticated but not allowed (for example a
  `client` account on an `/admin` endpoint, or a member on an owner-only
  operation).

**WebSocket connection fails:**
- The client must send an `auth` frame as the first message. The URL is
  `wss://host:9753/api/v1/buckets/{bucket}/events/{cid}`.
- Check the close code: `4000` invalid client ID, bucket name or device name;
  `4001` first frame was not a valid `auth` message;
  `4002` protocol version mismatch; `4003` invalid API key; `4008`
  authentication timeout.
- See [API → WebSocket Authentication Flow](api.md#authentication-flow).

**Rate limited (429 Too Many Requests):**
- The client IP exceeded a rate limit; see the limits in the
  [Environment Variables table](README.md#environment-variables).
- Behind a reverse proxy, make sure `HSYNC_TRUSTED_PROXIES` includes the
  proxy's IP so `X-Forwarded-For` is honoured.

### File operations fail

**Upload fails with "File too large":** the file exceeds
`HSYNC_MAX_UPLOAD_SIZE` (default 10 GiB). Raise the limit or split the file.

**Upload fails with "Insufficient disk space":** the server checks
`HSYNC_MIN_FREE_DISK_SPACE` first. Free disk space, or set it to `0` to disable
the check. The value needs an explicit unit (`HSYNC_MIN_FREE_DISK_SPACE=500MB`).

**HTTP 413 "Request body too large":** the body exceeds
`HSYNC_MAX_REQUEST_BODY_SIZE` (default `HSYNC_MAX_UPLOAD_SIZE` + 64 MiB). Raise
it, or keep it consistent with `HSYNC_MAX_UPLOAD_SIZE`. A delta upload that
would rebuild a file larger than `HSYNC_MAX_UPLOAD_SIZE` is rejected too; the
client falls back to a full upload.

**Upload returns 409 Conflict:** an identical file (same SHA-256) already
exists, or the upload lost the causal arbitration (superseded by a newer
version, or its content was kept as a `_conflicted_copy_`). These are normal
outcomes; the client handles them.

**Download fails with 404:** the file does not exist in that bucket. Check the
bucket name and path.

**"Path traversal" error:** the file path must not contain `..` or start with
`/`.

### Performance issues

- **Slow file listings:** buckets with very many files (>100k) are slow to
  list. Organise files into subdirectories.
- **High memory usage:** reduce `HSYNC_WS_MAX_CONNECTIONS` if memory is
  constrained.
- **Slow uploads/downloads:** check bandwidth and latency. Downloads are
  zstd-compressed by default (files under 10 KB and already-compressed formats
  are skipped), and interrupted uploads resume from the last offset.

### Where to find server logs

| Deployment | Log location |
|------------|-------------|
| Docker (no `HSYNC_LOG_FILE`) | `docker logs hsync-server` |
| Docker (with `HSYNC_LOG_FILE`) | Inside the container at the configured path, or `docker logs` |
| Docker Compose | `docker compose logs server` |
| Systemd | `journalctl -u hsync-server` |
| Direct (Poetry) | stdout/stderr, or the configured log file |

For more detail, set `HSYNC_LOG_LEVEL=debug`:

```bash
HSYNC_LOG_LEVEL=debug ./docker.sh start
```

### Common error codes

| HTTP Status | Meaning | Common causes |
|-------------|---------|---------------|
| 400 | Bad Request | Invalid parameters, malformed request |
| 401 | Unauthorized | Missing or invalid API key |
| 403 | Forbidden | Not allowed (role, bucket membership, quota) |
| 404 | Not Found | Bucket or file does not exist |
| 409 | Conflict | Duplicate content, or upload superseded / lost the tie-break |
| 422 | Unprocessable Entity | Request body validation failed |
| 429 | Too Many Requests | Rate limit exceeded |
| 500 | Internal Server Error | Unexpected server error |
| 507 | Insufficient Storage | Not enough free disk space for the write, or the disk filled during it |

The complete list is in [API → Error Codes Reference](api.md#error-codes-reference).

## See also

- [Documentation index](README.md)
- [API Reference](api.md)
- [Sync Flow](sync-flow.md)
- [Deployment Guide](deployment.md)

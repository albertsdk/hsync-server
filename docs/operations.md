# HSYNC Server — Operations Guide

This guide covers day-to-day operations of the HSYNC Server: backup and restore,
upgrade procedures, monitoring, and performance guidelines.

> For deployment instructions (Docker Compose, reverse proxy, systemd) see the
> [Deployment Guide](deployment.md).

---

## Table of Contents

- [Persistent Data](#persistent-data)
- [Backup and Restore](#backup-and-restore)
- [Certificate rotation](#certificate-rotation)
- [Upgrade Guide](#upgrade-guide)
- [Monitoring](#monitoring)
- [Performance and Limits](#performance-and-limits)

---

## Persistent Data

Everything that must survive container recreations and upgrades lives on the
host in **one data directory** with plain subdirectories:

| Host directory | Container path | Contents |
|----------------|----------------|----------|
| `<data>/buckets` | `/project/buckets` | All uploaded files, one sub-directory per bucket |
| `<data>/state` | `/project/state` | per-bucket state DBs + global `_auth.db` (causal versions, tombstones, accounts) |
| `<data>/certs` | `/project/certs` | Auto-generated SSL certificates (if using built-in SSL) |
| `<data>/logs` | `/project/logs` | Log files (if `HSYNC_LOG_FILE` is set) |

`./docker.sh` uses `<data> = hsync-data/` next to the script (override with
`HSYNC_DATA_DIR`); the Compose installer generates `<data> =
<install-dir>/hsync-data` and exports it as `HSYNC_DATA_DIR` in its `.env`.
The directories are bind-mounted into the container, which runs as the
invoking host user (`HSYNC_UID`/`HSYNC_GID`), so the files are always owned
by that user and never need `chown`.

> **Note**: Causal versions, tombstones, accounts and membership live in
> `HSYNC_STATE_DIR` (`/project/state/server/<bucket>.db` per bucket plus
> `_auth.db`), not inside the buckets directory. The bytes an overwrite replaces
> or a delete removes are preserved under `HSYNC_STATE_DIR/history/<bucket>/`
> (see [Preserved versions](#preserved-versions-history)). Back up the whole data
> directory.

---

## Backup and Restore

### What to back up

Back up the **whole data directory**: it contains the uploaded files, the
causal state (versions and tombstones) and the TLS identity. A complete
recovery of the recommended installer deployment must also preserve:

- the private `.env`, containing the API key and private-key password.

Losing either the `certs/` directory or its password changes the server TLS
identity and requires every client to establish trust again.

> **Why back up periodically, not only before upgrades**: the server applies
> every deletion requested by an authenticated client — the mass-deletion
> guard is a client-side feature. A misconfigured client (for example one
> started with `--no-mass-delete-guard`) or a leaked API key can therefore
> empty a bucket, and a recent backup is the only server-side way to
> roll back. Because the backup also includes the tombstones, a restore does
> not resurrect files that were legitimately deleted.

### Compose installer backup

Stop the canonical Compose deployment and archive its data directory plus its
private configuration:

```bash
INSTALL_DIR="$HOME/.local/share/hsync-server"
DATA_DIR=$(grep '^HSYNC_DATA_DIR=' "$INSTALL_DIR/.env" | cut -d= -f2-)
BACKUP_DIR="$HOME/hsync-backups"
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP_DIR"

docker compose -f "$INSTALL_DIR/compose.yaml" --project-directory "$INSTALL_DIR" stop
install -m 600 "$INSTALL_DIR/.env" "$BACKUP_DIR/hsync-config-$TIMESTAMP.env"
tar -czf "$BACKUP_DIR/hsync-data-$TIMESTAMP.tar.gz" -C "$DATA_DIR" buckets state certs
docker compose -f "$INSTALL_DIR/compose.yaml" --project-directory "$INSTALL_DIR" start
```

Store the archive and `.env` backup together in a location with access controls
appropriate for secrets.

### Compose installer restore

Restore only into a stopped server, and keep the current data directory as a
safety copy until the restored data has been verified:

```bash
INSTALL_DIR="$HOME/.local/share/hsync-server"
DATA_DIR=$(grep '^HSYNC_DATA_DIR=' "$INSTALL_DIR/.env" | cut -d= -f2-)
ARCHIVE="$HOME/hsync-backups/hsync-data-20260101-120000.tar.gz"
CONFIG_BACKUP="$HOME/hsync-backups/hsync-config-20260101-120000.env"

docker compose -f "$INSTALL_DIR/compose.yaml" --project-directory "$INSTALL_DIR" stop
mv "$DATA_DIR" "$DATA_DIR.bak.$(date +%Y%m%d)"
mkdir -p "$DATA_DIR"
tar -xzf "$ARCHIVE" -C "$DATA_DIR"
install -m 600 "$CONFIG_BACKUP" "$INSTALL_DIR/.env"
```

After inspecting the restored directory, start the server and run the
verification below. Keep the safety copy until the restore is confirmed.

### Backup strategies

**Method 1: Full backup with server stop (recommended for consistency)**

Best for scheduled backups when a brief downtime (~30 seconds) is acceptable.

```bash
#!/bin/bash
# backup-hsync.sh — run daily via cron
BACKUP_DIR="/var/backups/hsync"
TIMESTAMP=$(date +%Y%m%d-%H%M%S)
RETENTION_DAYS=30
mkdir -p "$BACKUP_DIR"

./docker.sh stop
tar -czf "$BACKUP_DIR/hsync-data-$TIMESTAMP.tar.gz" -C hsync-data buckets state certs
./docker.sh start --env-file prod.env

# Rotate old backups
find "$BACKUP_DIR" -name "hsync-data-*.tar.gz" -mtime +$RETENTION_DAYS -delete
```

**Method 2: Zero-downtime via filesystem snapshots (LVM/ZFS/btrfs)**

For high-availability deployments where stopping the server is not acceptable:

```bash
# ZFS example
zfs snapshot tank/hsync-buckets@backup-$(date +%Y%m%d)
zfs send tank/hsync-buckets@backup-$(date +%Y%m%d) | gzip > backup.zfs.gz

# LVM example
lvcreate -L 1G -s -n hsync-buckets-snap /dev/vg0/hsync-buckets
mount /dev/vg0/hsync-buckets-snap /mnt/snap
tar -czf backup.tar.gz -C /mnt/snap .
umount /mnt/snap
lvremove -f /dev/vg0/hsync-buckets-snap
```

**Method 3: Hot backup via `docker cp` (acceptable for small buckets)**

```bash
BACKUP_DIR="/var/backups/hsync"
TIMESTAMP=$(date +%Y%m%d-%H%M%S)
docker cp hsync-server:/project/buckets /tmp/hsync-buckets-backup
tar -czf "$BACKUP_DIR/hsync-buckets-$TIMESTAMP.tar.gz" -C /tmp hsync-buckets-backup .
rm -rf /tmp/hsync-buckets-backup
```

> **Warning**: `docker cp` on a live container is not atomic — files changed
> during the copy may be inconsistent. For buckets larger than a few GB, prefer
> Method 1 or 2.

### Restore

```bash
# 1. Stop the server
./docker.sh stop

# 2. (Optional) Rename the current data directory for safety
mv hsync-data hsync-data.bak.$(date +%Y%m%d)

# 3. Restore from backup
BACKUP_DIR="/var/backups/hsync"
mkdir -p hsync-data
tar -xzf "$BACKUP_DIR/hsync-data-20250101-120000.tar.gz" -C hsync-data

# 4. Start the server
./docker.sh start --env-file prod.env
```

### Restore verification

After restoring, verify the server sees the files correctly:

```bash
INSTALL_DIR="$HOME/.local/share/hsync-server"
SERVER_URL="https://127.0.0.1:9753"  # Use the configured LAN IP when applicable.

# Export and verify the restored public certificate.
docker compose -f "$INSTALL_DIR/compose.yaml" --project-directory "$INSTALL_DIR" \
  cp server:/project/certs/server.crt "$INSTALL_DIR/server.crt"
curl --cacert "$INSTALL_DIR/server.crt" "$SERVER_URL/health"

# List files in each bucket
ADMIN_TOKEN="hs_HsyncAdminBuiltinId01_$(grep '^HSYNC_ADMIN_KEY=' "$INSTALL_DIR/.env" | cut -d= -f2-)"
curl --cacert "$INSTALL_DIR/server.crt" \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  "$SERVER_URL/api/v1/buckets/mybucket/files"
```

### Disaster recovery scenario

If you lose the entire server (hardware failure, VM destroyed):

1. Provision a new server with Docker and Docker Compose v2 installed.
2. Download and verify the same or target release installer.
3. Run it with `--no-start` and the original bind address.
4. Restore the `.env` and the data directory archive as described above.
5. Start the Compose deployment and verify the certificate fingerprint and files.
6. Update DNS or the client server address if the host address changed. A changed
   address requires a certificate rotation and renewed client trust.

---

## Certificate rotation

The server's TLS trust is established one of two ways. Pick the row that matches
your deployment — do **not** mix them.

### Reverse proxy (recommended for production)

Production deployments terminate HTTPS at a reverse proxy
([Reverse Proxy Configuration](reverse-proxy.md)); the server itself speaks plain
HTTP behind it and has **no certificate to rotate**. Rotation is the proxy's job
and is transparent to HSYNC clients, which validate the public chain (`chain`
policy, no pin):

```bash
# Nginx + certbot
sudo certbot renew && sudo systemctl reload nginx
```

Traefik and Caddy renew and reload automatically. Nothing in HSYNC changes, and
clients keep working without re-trusting anything.

### Built-in self-signed TLS (LAN / small deployments)

With `--ssl-cert-dir`, the server owns a self-signed certificate that clients
authenticate by **pinning its SHA-256 fingerprint**. The certificate is
long-lived (20 years), so rotation is a deliberate operation — after a suspected
key compromise, or to replace an expiring certificate:

1. **Announce the current fingerprint** and give clients **both** the old and
   the new one during the window:
   - Python client: pass `--server-fingerprint` twice (or set
     `HSYNC_SERVER_FINGERPRINT`), or `hsync trust server add <host> <new>` as a
     second accepted value;
   - Android: add the new fingerprint to the host's entry under *Trusted keys*
     (the old one stays until you remove it).
2. **Rotate** the certificate on the server host:

   ```bash
   sudo hsync-server admin tls rotate
   ```

   It prints the new fingerprint and re-reads/verifies the pair it wrote. In a
   container run `docker compose exec server python -m hsync_server admin tls
   rotate` instead.
3. **Restart the service.** `admin tls rotate` writes the files; a running
   server keeps serving the certificate it loaded at startup (uvicorn reads
   `ssl_certfile` once at bind) and there is no hot reload.

   ```bash
   sudo systemctl restart hsync-server      # or: docker compose restart server
   ```
4. **Verify the *served* certificate**, not the file — from a client:

   ```bash
   hsync trust server fingerprint HOST
   ```

   Compare it with the value printed in step 2. `sudo hsync-server admin tls
   fingerprint` reads the persisted file and therefore cannot detect a missed
   restart.
5. **Retire the old fingerprint** once every client has connected with the new
   one (`hsync trust server remove HOST OLD_FINGERPRINT`; remove the old row on
   Android).

> **Rotation is one-way.** The old keypair is replaced atomically and is not
> kept; a wrong rotation is recovered by rotating again and re-pinning, not by
> reverting. Back up `<data>/certs` (see
> [Backup and Restore](#backup-and-restore)) if you need to be able to restore
> the previous identity instead.
>
> `admin tls rotate` refuses to run when the certificate is provided explicitly
> with `HSYNC_SSL_CERTFILE`/`HSYNC_SSL_KEYFILE`: rotate that certificate with
> whatever issued it.

## Upgrade Guide

### Using `docker.sh` (single container)

```bash
# 1. Pull the latest code
git pull

# 2. Rebuild the image
./docker.sh build

# 3. Restart (reuses the env-file from the last start)
./docker.sh restart
```

To pin a specific version tag instead of building locally:

```bash
export HSYNC_VERSION=v1.0.0
./docker.sh build   # builds hsync:v1.0.0
./docker.sh start --env-file prod.env
```

### Recommended Compose installer

Download and verify the installer for the target release, then run it with the
same installation directory. It preserves secrets and the data directory,
updates the pinned image, and waits for the upgraded service to become healthy:

```bash
./install.sh --install-dir "$HOME/.local/share/hsync-server"
```

To upgrade to the newest stable release without looking up its tag, pass
`--version latest`: the installer resolves the latest GitHub Release and pins
the resolved `vX.Y.Z` image in `.env`:

```bash
./install.sh --install-dir "$HOME/.local/share/hsync-server" --version latest
```

An upgrade run verifies the image signature exactly like a fresh install (see
[Verify the container image](getting-started-script.md#verify-the-container-image));
on a host without `cosign`, pass `--no-verify`.

### Manual Docker Compose

```bash
docker compose pull
docker compose up -d
```

### Systemd (source checkout)

```bash
cd /opt/hsync/hsync-server
git pull
# re-run the Poetry install if dependencies changed (see CONTRIBUTING.md)
sudo systemctl restart hsync-server
```

### Version pinning

Always pin a specific version tag in production instead of `latest`:

```bash
docker pull ghcr.io/albertsdk/hsync-server:v1.0.0
```

Check the [releases page](https://github.com/albertsdk/hsync-server/releases)
for changelogs and migration notes before upgrading.

---

## Monitoring

### Health check

```bash
curl http://localhost:9753/health
# → 200 OK (empty body)
```

Use this endpoint for container orchestration liveness probes and load balancer
health checks.

### Prometheus metrics

```bash
curl http://localhost:9753/metrics \
  -H "Authorization: Bearer YOUR_ADMIN_TOKEN"
```

The `/metrics` endpoint requires an **admin** token (a `client` token gets
`403`: the figures aggregate every tenant's traffic) and exposes standard FastAPI metrics (request count, latency, response
size) via `prometheus-fastapi-instrumentator`, plus the delta-transfer metrics
below. Integrate with your existing Prometheus + Grafana stack, sending an
admin token as a bearer credential in the scrape configuration.

### Delta Transfer Metrics

Delta transfer operations expose the following Prometheus metrics:

- **`hsync_delta_transfer_total`**: Counter for delta transfer attempts
  - Labels: `direction` (upload/download), `status` (success/failure/rejected/conflict)
  - Use to track transfer success rates and identify failure patterns

- **`hsync_delta_bytes_saved`**: Counter for bytes saved by delta transfer
  - Label: `direction` (upload/download)
  - Use to measure bandwidth savings from delta transfer

- **`hsync_delta_transfer_duration_seconds`**: Histogram of transfer duration
  - Labels: `direction` (upload/download), `phase` (signatures/match/apply/data/total)
  - Buckets: 0.01s, 0.05s, 0.1s, 0.5s, 1s, 2s, 5s, 10s, 30s, 60s, 120s
  - Use to identify performance bottlenecks and slow transfers

- **`hsync_delta_block_change_ratio`**: Histogram of block change ratios
  - Label: `direction` (upload/download)
  - Buckets: 0.0, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0
  - Use to identify when files are too different for delta to be worthwhile

- **`hsync_delta_active_tokens`**: Gauge for currently active download tokens
  - Use to monitor token usage and detect token leaks

- **`hsync_delta_temp_storage_bytes`**: Gauge for total bytes used by temp files
  - Use to monitor temp storage usage and detect storage leaks

### Example Prometheus Queries

```promql
# Delta transfer success rate (last 5 minutes)
rate(hsync_delta_transfer_total{status="success"}[5m]) / rate(hsync_delta_transfer_total[5m])

# Average transfer duration (last 5 minutes)
rate(hsync_delta_transfer_duration_seconds_sum[5m]) / rate(hsync_delta_transfer_duration_seconds_count[5m])

# Bytes saved per minute
rate(hsync_delta_bytes_saved[1m])

# Active tokens (current)
hsync_delta_active_tokens

# Temp storage usage (current)
hsync_delta_temp_storage_bytes
```

### Alerting Recommendations

Consider setting up alerts for:

- High failure rate: `rate(hsync_delta_transfer_total{status="failure"}[5m]) > 0.1`
- Long transfer duration: `histogram_quantile(0.95, rate(hsync_delta_transfer_duration_seconds_bucket[5m])) > 30`
- Token leak: `hsync_delta_active_tokens > 900` (approaching 1000 limit)
- Storage leak: `hsync_delta_temp_storage_bytes > 9 * 1024 * 1024 * 1024` (approaching 10GB limit)

### Logging

In production, set `HSYNC_LOG_FORMAT=json` for structured logging that integrates
with log aggregation tools (Loki, ELK, Datadog, etc.):

```json
{"timestamp":"2026-01-07T15:30:00.123456Z","level":"INFO","module":"hsync_server.api.files.upload","message":"File uploaded","bucket":"mybucket","file":"documents/report.pdf","size":1048576}
```

### Log rotation

When file logging is enabled (`HSYNC_LOG_FILE`), the server rotates logs
automatically. Configure rotation with:

| Variable | Default | Description |
|----------|---------|-------------|
| `HSYNC_LOG_ROTATION` | `10 MB` | Rotate when the log file reaches this size |
| `HSYNC_LOG_RETENTION` | `7 days` | Keep rotated logs for this duration |
| `HSYNC_LOG_COMPRESSION` | `xz` | Compression algorithm for rotated logs |

---

## Performance and Limits

### Scalability guidelines

| Aspect | Limit / Guideline |
|--------|-------------------|
| **Buckets per server** | No hard limit; each bucket is a directory. Practical limit: thousands. |
| **Files per bucket** | No hard limit. Listing performance depends on filesystem `readdir` speed. For buckets with >100k files, consider subdirectories. |
| **Concurrent clients** | Up to `HSYNC_WS_MAX_CONNECTIONS` (default 1000). Each WebSocket connection uses ~50–100 KB of RAM. |
| **Max upload size** | Configurable via `HSYNC_MAX_UPLOAD_SIZE` (default 10 GiB). |
| **Max request body** | Configurable via `HSYNC_MAX_REQUEST_BODY_SIZE` (default = max upload + 64 MiB); rejected with `413` before the body is buffered. A body that is not a multipart transfer is held to `HSYNC_MAX_METADATA_REQUEST_BODY_SIZE` (default 1 MiB). |
| **Concurrent transfers** | `HSYNC_MAX_IN_FLIGHT_BODIES` (default 64) and its per-IP share `HSYNC_MAX_IN_FLIGHT_BODIES_PER_IP` (default 32) bound the transfer bodies received at once; excess requests get `503`. |
| **Concurrent downloads** | `HSYNC_MAX_CONCURRENT_DOWNLOADS` (default 64) bounds the streams served at once; excess requests get `503` with `Retry-After`. |
| **Concurrent key verifications** | `HSYNC_MAX_CONCURRENT_KDF` (default 1) bounds the scrypt work, so a burst of invalid tokens cannot pin gigabytes of memory. A transfer body is authenticated before it is read; `HSYNC_PREAUTH_KDF_WAIT_SECONDS` (default 2) bounds how long that gate waits for a slot before refusing with `503`. |
| **Body stall** | `HSYNC_BODY_STALL_TIMEOUT_SECONDS` (default 120) abandons a request body that stops making progress, releasing its in-flight slot (`408`). |
| **Concurrent uploads** | Served by the single server process (see [One process per state directory](#one-process-per-state-directory)); bounded by the concurrent-transfer limits above. |

### One process per state directory

The server keeps each bucket's version history, the file hash cache, the
WebSocket connections and the rate-limit counters in the memory of its process.
Exactly one server process may therefore serve an `HSYNC_STATE_DIR`: on startup
the server takes an exclusive lock on `HSYNC_STATE_DIR/server/.server.lock` and
holds it until it stops. A second server on the same state directory — another
`hsync-server` instance, a container sharing the same volume, or uvicorn
started with several worker processes — stops at startup with:

```text
Another HSYNC server process is already serving the state directory …
```

Stop the other instance, or give each instance its own `HSYNC_STATE_DIR` (and
its own buckets directory). The `hsync-server admin …` commands run while the
server is serving, except the two that drop a bucket's sync history (see
[Roles and Permissions → CLI Tools](roles-and-permissions.md#cli-tools)).

### Large file behavior

- **Files > 1 GB**: Uploads are resumable (offset-based). The server streams
  downloads without loading the entire file into memory.
- **Memory usage**: The server uses `aiofiles` for async I/O and streams file
  content in chunks. A 10 GB upload will not consume 10 GB of RAM.
- **Request body buffering**: The HTTP body is parsed and spooled to a temporary
  file before the handler runs, so it is bounded by `HSYNC_MAX_REQUEST_BODY_SIZE`;
  a request over that cap is rejected with `413` as soon as it is detected,
  before it can fill disk.
- **Disk space**: The server checks `HSYNC_MIN_FREE_DISK_SPACE` before accepting
  uploads and rejects them if disk space is too low. The value is a size with an
  explicit unit (`HSYNC_MIN_FREE_DISK_SPACE=500MB`; `0` disables the check).

### Conflicted copies

A concurrent conflict keeps both sides: the losing bytes are preserved next to
the winner as `<stem>_conflicted_copy_<timestamp>_<cid>.<ext>`. They are ordinary
synced files and are retained. To reclaim old ones, run the opt-in maintenance
command — it deletes only the canonical conflict-copy names, through the normal
tombstone path, and is per-bucket and dry-runnable:

```bash
sudo hsync-server admin maintenance prune-conflicts --older-than-days 30
sudo hsync-server admin maintenance prune-conflicts --bucket photos --older-than-days 30 --dry-run
```

### Interrupted overwrite snapshots

An overwrite keeps the previous bytes in `<path>.backup` until the new content is
published, then removes the snapshot. If the process dies in that window the
snapshot stays behind: it is hidden from listings, so nothing else reclaims it.
While the file itself is missing the snapshot is the **last complete copy** — the
server serves it as a fallback — so the sweep below only removes snapshots whose
file exists again:

```bash
sudo hsync-server admin maintenance prune-backups --older-than-days 7
sudo hsync-server admin maintenance prune-backups --bucket photos --older-than-days 7 --dry-run
```

### Preserved versions (history)

A bucket stores one current version per path, so a write that replaces a file or
a delete destroys what was there. The server therefore keeps a copy of exactly
those bytes, per bucket, in `<data>/state/history/<bucket>/` — outside the
buckets, so no client ever sees them and the protocol is unchanged. Each entry
records the path, size, mode, mtime, SHA-256 and why it was kept (`overwrite` or
`delete`).

Two bounds keep the store small. The **age** bound drops an entry after 7 days;
the **size** bound allows the store 10 % of the filesystem that hosts it, never
less than 512 MiB, and reclaims the oldest entries first. An overwrite that only
replaces the same bytes is still copied once, so a hot path rewritten in a loop
is bounded by the size share rather than by the number of writes.

Inspect what is preserved, then reclaim it (age first, then the size share):

```bash
sudo hsync-server admin history list
sudo hsync-server admin history list --bucket photos --json
```

```bash
sudo hsync-server admin history prune --dry-run
sudo hsync-server admin history prune --older-than-days 3
sudo hsync-server admin history prune --bucket photos --max-size 2048
```

`--max-size` is the byte budget in MB and `0` leaves the age bound alone; the
default is the size share above.

The server applies those bounds itself: the retention sweep runs once at startup
and then once a day, so a deployment that never runs a command still stays within
the window and the share. A failed sweep is logged and retried on the next pass
instead of stopping the server. The commands above are for an on-demand sweep,
`--dry-run` to see the targets first, or a bucket-specific cleanup. Add
`<data>/state/history` to the backup set when the preserved versions matter.

A deployment with no shell (a container or an appliance) reaches the same store
over the admin API: `GET /api/v1/admin/buckets/{bucket}/history` and
`POST /api/v1/admin/buckets/{bucket}/history/{entry_id}/restore` — see
[API → Admin](api.md#admin).

### Restore a preserved version

Put an entry back at the path its record names:

```bash
sudo hsync-server admin history restore ENTRY_ID --bucket photos
```

The id comes from the first column of `history list` (the `entry_id` field with
`--json`). The file reappears with its recorded bytes, mtime and permissions, and
the restore counts as a normal server write: the path stops being reported as
deleted and connected clients download it on their next cycle. No live event is
broadcast, so a client that is already idle notices on its next sync.

```bash
sudo hsync-server admin history restore ENTRY_ID --bucket photos --json
```

The command writes JSON (`status`, `path`, `file`, `size`) and exits `0` even
when `status` is not `restored`, so a script can react to `conflict`, `missing`
or `damaged` instead of parsing an error.

A path that is already occupied is left untouched unless you ask otherwise;
`--overwrite` replaces it and preserves the content it replaces, so the
replacement is recoverable too:

```bash
sudo hsync-server admin history restore ENTRY_ID --bucket photos --overwrite
```

Restoring the same bytes twice reports `unchanged` and writes nothing. A
preserved copy whose content no longer matches its recorded SHA-256 is never
published: the command reports `damaged` and leaves the path as it is.

### Network bandwidth

- **Compression**: Zstandard (zstd) compression is enabled by default for
  downloads. Files under 10 KB and already-compressed formats (`.jpg`, `.png`,
  `.mp4`, `.zip`, etc.) are skipped.
- **WebSocket overhead**: Each event message is a small JSON payload (typically
  < 1 KB). The fan-out is proportional to the number of connected clients.

---

## See also

- [Deployment Guide](deployment.md) — Docker Compose, reverse proxy, systemd.
- [Getting Started](getting-started.md) — chooser between the Docker and native
  install paths.
- [API Reference](api.md) — complete REST + WebSocket contract.
- [FAQ](faq.md) — frequently asked questions and troubleshooting.

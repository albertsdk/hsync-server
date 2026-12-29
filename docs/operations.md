# HSYNC Server — Operations Guide

Day-to-day operation of the HSYNC Server: backup and restore, certificate
rotation, upgrades, monitoring and limits.

> To deploy (Docker Compose, reverse proxy, systemd) see the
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
host in **one data directory**:

| Host directory | Container path | Contents |
|----------------|----------------|----------|
| `<data>/buckets` | `/project/data/buckets` | Uploaded files, one sub-directory per bucket |
| `<data>/state` | `/project/data/state` | Per-bucket state DBs (causal versions, tombstones) and `_auth.db` (accounts, membership), plus preserved versions in `history/` (see [Preserved versions](#preserved-versions-history)) |
| `<data>/certs` | `/project/data/certs` | Auto-generated SSL certificates (built-in SSL) |
| `<data>/logs` | `/project/data/logs` | Log files (if `HSYNC_LOG_FILE` is set) |

`./docker.sh` uses `<data> = hsync-data/` next to the script (override with
`HSYNC_DATA_DIR`); the Compose installer uses `<install-dir>/hsync-data` and
exports it as `HSYNC_DATA_DIR` in its `.env`. The container runs as the invoking
host user (`HSYNC_UID`/`HSYNC_GID`), so no `chown` is needed.

Back up the whole data directory.

The container gets it as **one mount** (`/project/data`): preserved versions
are hard links to bucket files, which cannot cross mounts. With separate mounts
every preserved version is a full copy.

---

## Backup and Restore

### What to back up

Back up the **whole data directory**: uploaded files, causal state (versions
and tombstones) and the TLS identity. For the recommended installer deployment
also keep the private `.env`, which holds the admin key (`HSYNC_ADMIN_KEY`).

Losing `certs/` changes the server TLS identity (the private key is stored
unencrypted, protected by file permissions) and every client must establish
trust again.

> **Back up periodically, not only before upgrades.** The server applies every
> deletion an authenticated client requests; the mass-deletion guard is
> client-side. A misconfigured client (for example one started with
> `--no-mass-delete-guard`) or a leaked API key can empty a bucket, and a recent
> backup is the only server-side way to roll back. The backup includes
> tombstones, so a restore does not resurrect legitimately deleted files.

### Compose installer backup

Stop the Compose deployment and archive its data directory and private
configuration:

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

Store the archive and the `.env` backup together, with access controls suited to
secrets.

### Compose installer restore

Restore only into a stopped server, and keep the current data directory as a
safety copy until the restore is verified:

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

Then start the server and run the [verification](#restore-verification) below.

### Backup strategies

**Method 1: Full backup with server stop (recommended for consistency)**

Best for scheduled backups when a brief downtime is acceptable.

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

When stopping the server is not acceptable:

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

**Method 3: Hot backup via `docker cp` (small buckets only)**

```bash
BACKUP_DIR="/var/backups/hsync"
TIMESTAMP=$(date +%Y%m%d-%H%M%S)
docker cp hsync-server:/project/data/buckets /tmp/hsync-buckets-backup
tar -czf "$BACKUP_DIR/hsync-buckets-$TIMESTAMP.tar.gz" -C /tmp hsync-buckets-backup .
rm -rf /tmp/hsync-buckets-backup
```

> **Warning**: `docker cp` on a live container is not atomic; files changed
> during the copy may be inconsistent. For buckets larger than a few GB, use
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

After restoring, check that the server sees the files:

```bash
INSTALL_DIR="$HOME/.local/share/hsync-server"
SERVER_URL="https://127.0.0.1:9753"  # Use the configured LAN IP when applicable.

# Export and verify the restored public certificate.
docker compose -f "$INSTALL_DIR/compose.yaml" --project-directory "$INSTALL_DIR" \
  cp server:/project/data/certs/server.crt "$INSTALL_DIR/server.crt"
curl --cacert "$INSTALL_DIR/server.crt" "$SERVER_URL/health"

# List files in each bucket
ADMIN_TOKEN="hs_HsyncAdminBuiltinId01_$(grep '^HSYNC_ADMIN_KEY=' "$INSTALL_DIR/.env" | cut -d= -f2-)"
curl --cacert "$INSTALL_DIR/server.crt" \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  "$SERVER_URL/api/v1/buckets/mybucket/files"
```

### Disaster recovery scenario

If you lose the entire server (hardware failure, VM destroyed):

1. Provision a server with Docker and Docker Compose v2.
2. Download and verify the installer for the same or target release.
3. Run it with `--no-start` and the original bind address.
4. Restore the `.env` and the data archive as described above.
5. Start the deployment and verify the certificate fingerprint and files.
6. Update DNS or the client server address if the host address changed. A
   changed address requires a certificate rotation and renewed client trust.

---

## Certificate rotation

How TLS trust works depends on your deployment; do **not** mix the two cases.

### Reverse proxy (recommended for production)

Behind a reverse proxy ([Reverse Proxy Configuration](reverse-proxy.md)) the
server speaks plain HTTP and has **no certificate to rotate**. The proxy renews
its certificate, and HSYNC clients keep working without re-trusting anything:

```bash
# Nginx + certbot
sudo certbot renew && sudo systemctl reload nginx
```

Traefik and Caddy renew and reload automatically.

### Built-in self-signed TLS (LAN / small deployments)

With built-in TLS (`--ssl`), the server owns a self-signed certificate (valid
20 years) that clients authenticate by **pinning its SHA-256 fingerprint**.
Rotate it after a suspected key compromise or to replace an expiring
certificate:

1. **Give clients both the old and the new fingerprint** during the window:
   - Python client: pass `--server-fingerprint` twice (or set
     `HSYNC_SERVER_FINGERPRINTS`). A pin stored with `hsync trust server add`
     holds a single fingerprint: `hsync trust server add <host> <new>` replaces
     the old one;
   - Android: add the new fingerprint to the host's entry under *Trusted keys*
     (the old one stays until you remove it).
2. **Rotate** the certificate on the server host:

   ```bash
   sudo hsync-server admin tls rotate
   ```

   It prints the new fingerprint. In a container run
   `docker compose exec server python -m hsync_server admin tls rotate`
   instead.
3. **Restart the service.** A running server keeps serving the certificate it
   loaded at startup; there is no hot reload.

   ```bash
   sudo systemctl restart hsync-server      # or: docker compose restart server
   ```
4. **Verify the *served* certificate**, from a client:

   ```bash
   hsync trust server fingerprint HOST
   ```

   Compare it with the value printed in step 2. `sudo hsync-server admin tls
   fingerprint` reads the file on disk, so it cannot detect a missed restart.
5. **Retire the old fingerprint** once every client has connected with the new
   one: drop the old `--server-fingerprint` value, or re-pin with
   `hsync trust server add HOST NEW_FINGERPRINT`; remove the old row on
   Android.

> **Rotation is one-way.** The old keypair is not kept; recover from a wrong
> rotation by rotating again and re-pinning. Back up `<data>/certs` (see
> [Backup and Restore](#backup-and-restore)) if you may need the previous
> identity.
>
> `admin tls rotate` refuses to run when the certificate comes from
> `HSYNC_SSL_CERTFILE`/`HSYNC_SSL_KEYFILE`: rotate it with whatever issued it.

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

Download and verify the installer for the target release and run it with the
same installation directory. It keeps your secrets and data, updates the pinned
image and waits for the service to become healthy:

```bash
./install.sh --install-dir "$HOME/.local/share/hsync-server"
```

To upgrade to the newest stable release, pass `--version latest`; the installer
pins the resolved `vX.Y.Z` image in `.env`:

```bash
./install.sh --install-dir "$HOME/.local/share/hsync-server" --version latest
```

The image signature is verified as in a fresh install (see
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

In production, pin a version tag instead of `latest`:

```bash
docker pull ghcr.io/albertsdk/hsync-server:v1.0.0
```

Read the [release notes](https://github.com/albertsdk/hsync-server/releases)
before upgrading.

---

## Monitoring

### Health check

```bash
curl http://localhost:9753/health
# → 200 OK (empty body)
```

Use it for liveness probes and load balancer health checks.

### Prometheus metrics

```bash
curl http://localhost:9753/metrics \
  -H "Authorization: Bearer YOUR_ADMIN_TOKEN"
```

`/metrics` requires an **admin** token (a `client` token gets `403`, because
the figures aggregate every tenant's traffic). It exposes request count,
latency and response size, plus the delta-transfer metrics below. Configure your
Prometheus scrape job to send the admin token as a bearer credential.

### Delta Transfer Metrics

| Metric | Type | Labels | Use |
|--------|------|--------|-----|
| `hsync_delta_transfer_total` | counter | `direction` (upload/download), `status` (success/failure/rejected/already_applied) | Success rate, failure patterns |
| `hsync_delta_bytes_saved` | counter | `direction` | Bandwidth saved by delta transfer |
| `hsync_delta_transfer_duration_seconds` | histogram | `direction`, `phase` (signatures/match/apply/data/total) | Slow transfers |
| `hsync_delta_block_change_ratio` | histogram | `direction` | Files too different for delta to pay off |
| `hsync_delta_active_tokens` | gauge | — | Active download tokens; detects leaks |
| `hsync_delta_temp_storage_bytes` | gauge | — | Temp file usage; detects leaks |

```promql
# Delta transfer success rate (last 5 minutes)
rate(hsync_delta_transfer_total{status="success"}[5m]) / rate(hsync_delta_transfer_total[5m])

# Average transfer duration (last 5 minutes)
rate(hsync_delta_transfer_duration_seconds_sum[5m]) / rate(hsync_delta_transfer_duration_seconds_count[5m])
```

Suggested alerts:

- High failure rate: `rate(hsync_delta_transfer_total{status="failure"}[5m]) > 0.1`
- Long transfers: `histogram_quantile(0.95, rate(hsync_delta_transfer_duration_seconds_bucket[5m])) > 30`
- Token leak: `hsync_delta_active_tokens > 900` (approaching 1000 limit)
- Storage leak: `hsync_delta_temp_storage_bytes > 9 * 1024 * 1024 * 1024` (approaching 10GB limit)

### Logging

Set `HSYNC_LOG_FORMAT=json` for structured logs that log aggregators (Loki, ELK,
Datadog, …) can ingest:

```json
{"timestamp":"2026-01-07T15:30:00.123456Z","level":"INFO","module":"hsync_server.api.files.upload","message":"File uploaded","bucket":"mybucket","file":"documents/report.pdf","size":1048576}
```

### Log rotation

With `HSYNC_LOG_FILE` set, the server rotates logs automatically:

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
| **Buckets / files** | No hard limit. For buckets with >100k files, use subdirectories. |
| **Concurrent clients** | Up to `HSYNC_WS_MAX_CONNECTIONS` (default 1000). |
| **Max upload size** | Configurable via `HSYNC_MAX_UPLOAD_SIZE` (default 10 GiB). |
| **Max request body** | Configurable via `HSYNC_MAX_REQUEST_BODY_SIZE` (default = max upload + 64 MiB); rejected with `413` before the body is buffered. A body that is not a multipart transfer is held to `HSYNC_MAX_METADATA_REQUEST_BODY_SIZE` (default 1 MiB). |
| **Concurrent transfers** | `HSYNC_MAX_IN_FLIGHT_BODIES` (default 64) and its per-IP share `HSYNC_MAX_IN_FLIGHT_BODIES_PER_IP` (default 32) bound the transfer bodies (multipart uploads and delta signature batches) received at once; excess requests get `503`. |
| **Concurrent downloads** | `HSYNC_MAX_CONCURRENT_DOWNLOADS` (default 64) bounds the streams served at once; excess requests get `503` with `Retry-After`. |
| **Failed authentications** | `HSYNC_RATE_LIMIT_AUTH` (default 30/minute) bounds the failed token verifications per client network; once spent, further failures from that network get `429` until the budget refills, while valid tokens keep working. |
| **Bucket name probing** | `HSYNC_RATE_LIMIT_BUCKET_PROBE` (default 10/hour) bounds, per account, the bucket names refused because another account holds them; once spent, the account's bucket creations get `429` until it refills. |
| **Request head deadline** | A connection must deliver each request line and its headers within 30 seconds of opening (after TLS) or of the previous response; a client that trickles them is disconnected (`hsync_server/http_protocol.py`). Not configurable. |
| **Body stall** | `HSYNC_BODY_STALL_TIMEOUT_SECONDS` (default 120) abandons a request body that stops making progress, releasing its in-flight slot (`408`). |

### One process per state directory

Exactly one server process may serve an `HSYNC_STATE_DIR`: it holds an
exclusive lock on `HSYNC_STATE_DIR/server/.server.lock` until it stops. A second
server on the same state directory (another `hsync-server`, a container sharing
the volume, or uvicorn with several workers) stops at startup with:

```text
Another HSYNC server process is already serving the state directory …
```

Stop the other instance, or give each its own `HSYNC_STATE_DIR` and buckets
directory. The `hsync-server admin …` commands run while the server is serving,
except the two that drop a bucket's sync history (see
[Roles and Permissions → CLI Tools](roles-and-permissions.md#cli-tools)).

### Large file behavior

- **Large files**: uploads are resumable and downloads are streamed; a 10 GB
  upload does not need 10 GB of RAM.
- **Request size**: a request over `HSYNC_MAX_REQUEST_BODY_SIZE` is rejected
  with `413` as soon as it is detected.
- **Disk space**: uploads are rejected when free space falls below
  `HSYNC_MIN_FREE_DISK_SPACE`, a size with a unit (`500MB`; `0` disables the
  check).

### Conflicted copies

A concurrent conflict keeps both sides: the losing bytes are saved next to the
winner as `<stem>_conflicted_copy_<timestamp>_<cid>.<ext>`. They are ordinary
synced files and are kept. To reclaim old ones, run the maintenance command; it
deletes only files with that name pattern and can be limited to one bucket or
run with `--dry-run`:

```bash
sudo hsync-server admin maintenance prune-conflicts --older-than-days 30
sudo hsync-server admin maintenance prune-conflicts --bucket photos --older-than-days 30 --dry-run
```

Without a shell, use the admin API: see
[API → Operator views and maintenance](api.md#operator-views-and-maintenance).

### Interrupted overwrite snapshots

While a file is being replaced, the server holds a private snapshot of the
previous bytes, hidden from listings, to restore it if the publish fails; the
durable copy is the [history entry](#preserved-versions-history). A process
that dies in that window leaves the snapshot behind. This sweep removes them:

```bash
sudo hsync-server admin maintenance prune-backups --older-than-days 7
sudo hsync-server admin maintenance prune-backups --bucket photos --older-than-days 7 --dry-run
```

Without a shell, use the admin API: see
[API → Operator views and maintenance](api.md#operator-views-and-maintenance).

### Preserved versions (history)

When a write replaces a file or a delete removes it, the server keeps a copy of
the replaced bytes in `<data>/state/history/<bucket>/`, outside the buckets, so
clients never see it. Each entry records the path, size, mode, mtime, SHA-256
and why it was kept (`overwrite` or `delete`).

Two bounds keep the store small: entries older than
`HSYNC_HISTORY_RETENTION_DAYS` (7 by default) are dropped, and the store may
use 10 % of its filesystem (at least 512 MiB), reclaiming the oldest entries of
the bucket with the most history first.

`HSYNC_HISTORY_RETENTION_DAYS=0` turns the store off: replaced and deleted
content is not kept, and the next sweep removes the entries already stored. A
wrong overwrite or delete can then be undone only from your backups.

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

`--max-size` is the size budget in MB; `0` applies only the age bound. The
server runs this sweep itself at startup and then daily, so the commands are
for on-demand or per-bucket cleanup. Include `<data>/state/history` in your
backups if preserved versions matter.

Without a shell (container or appliance), use the admin API:
`GET /api/v1/admin/buckets/{bucket}/history` and
`POST /api/v1/admin/buckets/{bucket}/history/{entry_id}/restore`; see
[API → Admin](api.md#admin).

### Restore a preserved version

Put an entry back at the path its record names:

```bash
sudo hsync-server admin history restore ENTRY_ID --bucket photos
```

The id is the first column of `history list` (the `entry_id` field with
`--json`). The file reappears with its recorded bytes, mtime and permissions
and counts as a normal server write: connected clients download it on their next
sync cycle.

```bash
sudo hsync-server admin history restore ENTRY_ID --bucket photos --json
```

With `--json` the command prints `status`, `path`, `file` and `size`, and exits
`0` even when `status` is not `restored`, so a script can react to `conflict`,
`missing` or `damaged`.

An occupied path is left untouched unless you pass `--overwrite`, which also
preserves the content it replaces:

```bash
sudo hsync-server admin history restore ENTRY_ID --bucket photos --overwrite
```

Restoring the same bytes twice reports `unchanged`. A copy whose content no
longer matches its recorded SHA-256 is never published (`damaged`).

### Network bandwidth

Downloads are zstd-compressed by default; files under 10 KB and
already-compressed formats (`.jpg`, `.png`, `.mp4`, `.zip`, …) are skipped.

---

## See also

- [Deployment Guide](deployment.md) — Docker Compose, reverse proxy, systemd.
- [Getting Started](getting-started.md) — chooser between install paths.
- [API Reference](api.md) — REST + WebSocket contract.
- [FAQ](faq.md) — questions and troubleshooting.

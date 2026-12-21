# Delta Transfer (rsync-style block sync)

Delta transfer is an **rsync-style block-level** protocol that cuts bandwidth
when syncing large files with small changes. Instead of the whole file, only
the changed blocks travel over the network: a 100 MB video with a 1 MB edit
costs about 1 MB, not 100 MB.

It works like this: the file is split into blocks, each with a weak (Adler32)
and a strong (SHA-256) checksum. Blocks of the old and new versions are matched
with a rolling checksum, and only the unmatched bytes are sent as literal data.
Matching blocks are reused from the base file.

## When delta transfer triggers

It is attempted automatically when **all** of these hold:

1. The file is ≥ 256 KB (server mode) or ≥ 1 MB (p2p mode).
2. A previously synced version of the file is recorded in the per-bucket state
   database.
3. The direction fits: for an **upload**, the local file changed; for a
   **download**, the local file is still the recorded base and the remote file
   changed.
4. Both peers support delta transfer (see
   [Capability negotiation](#capability-negotiation)).

Otherwise the file is transferred in full. You never have to choose manually.

Block size adapts to the file size:

| File size | Block size |
|-----------|------------|
| < 1 MB | 4 KB |
| 1–10 MB | 16 KB |
| 10–100 MB | 64 KB |
| > 100 MB | 256 KB |

## REST endpoints

Four endpoints under `/api/v1/buckets/{bucket}/files/delta/`, each limited to
100 requests per minute:

| Method | Endpoint | Purpose |
|--------|----------|---------|
| `GET` | `/delta/signatures?path={path}` | Fetch block signatures of the server's base file (**upload delta**) |
| `POST` | `/delta/signatures` | Send client block signatures; the server returns delta instructions and a data URL (**download delta**) |
| `POST` | `/delta/apply` | Upload literal data and metadata; the server rebuilds the file (**upload delta**) |
| `GET` | `/delta/data/{token}` | Download the literal payload parked by the server (**download delta**) |

The `data_url` returned by `POST /delta/signatures` is a **single-use token**
that expires after 300 s.

## Upload delta flow

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server

    Note over C,S: ① Client detects local file changed
    C->>S: GET /delta/signatures?path=file.bin
    S-->>C: ② Block signatures of server's base
    C->>C: ③ Rolling checksum match (Adler32 + SHA-256)
    C->>C: ④ Compute delta ops (copy/data)
    C->>S: POST /delta/apply (metadata + literal payload)
    S->>S: ⑤ Rebuild file from ops
    S->>S: ⑥ Verify SHA-256
    S-->>C: ⑦ Success (200) or Conflict (409)
    Note over C: On failure → fall back to full upload
```

## Download delta flow

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server

    Note over C,S: ① Client detects remote file changed
    C->>C: ② Compute block signatures of local base
    C->>S: POST /delta/signatures (path + signatures)
    S->>S: ③ Match against server's new file
    S-->>C: ④ Delta instructions + data_url (or delta:false)
    C->>S: GET /delta/data/{token}
    S-->>C: ⑤ Literal payload
    C->>C: ⑥ Rebuild file from ops
    C->>C: ⑦ Verify SHA-256
    Note over C: On failure → fall back to full download
```

## Configuration

Delta transfer is **enabled by default**:

| Variable | Default | Description |
|----------|---------|-------------|
| `HSYNC_DELTA_ENABLED` | `true` | Enable/disable the delta endpoints on the server |
| `HSYNC_DELTA_TOKEN_TTL` | `300` | Seconds a literal-payload download token stays valid |
| `HSYNC_RATE_LIMIT_DELTA` | `100/minute` | Rate limit for the delta endpoints |

```bash
export HSYNC_DELTA_ENABLED=false   # disable delta transfer
```

Delta operations obey the same size guards as a full transfer: the rebuilt file
may not exceed `HSYNC_MAX_UPLOAD_SIZE`, the server must keep
`HSYNC_MIN_FREE_DISK_SPACE` free (a size such as `500MB`), and the signature
request body is capped at 50 MB. A delta that would break a guard is rejected
and the client falls back to a full upload.

`HSYNC_DELTA_MIN_FILE_SIZE` and `HSYNC_DELTA_MAX_CHANGE_RATIO` are **not server
settings**: the client decides whether a delta is worthwhile (minimum size,
maximum change ratio), so setting them on the server has no effect.

## Capability negotiation

Delta transfer is advertised as a `delta` capability in the REST handshake and
as a `delta=true` TXT key in LAN mDNS rendezvous. Peers use it only when
**both** sides advertise it; otherwise every transfer is a full transfer.

## Fallback behavior

Delta failures are **transparent**: on any failure the client falls back to a
full transfer, and delta failures do not consume retry attempts.

| Scenario | Behavior |
|----------|----------|
| Base file changed on the server during delta | `409 Conflict` → full upload (or stop, if the server already holds the target content) |
| Peer doesn't support delta | Full transfer |
| Network error or hash mismatch after rebuild | Retry with full transfer |
| Worthwhileness gate (> 50% change) | Full transfer |
| Server cannot park another literal payload for the account (`"reason": "delta_budget_exhausted"`) | Full download |

Concurrent delta applies on the same file are serialized. If two clients apply
at once, one succeeds and the other gets `409 Conflict` (base file changed).

## Metrics

| Metric | Type | Description |
|--------|------|-------------|
| `hsync_delta_transfer_total` | Counter | Delta attempts, by `status` (`success`, `failure`, `rejected`, `already_applied`) and `direction` (`upload`, `download`) |
| `hsync_delta_bytes_saved` | Counter | Estimated bytes saved (original size − transferred size) |
| `hsync_delta_transfer_duration_seconds` | Histogram | Duration by phase (`signatures`, `match`, `apply`, `data`, `total`) |
| `hsync_delta_block_change_ratio` | Histogram | Ratio of changed blocks (0.0 = none, 1.0 = all) |
| `hsync_delta_active_tokens` | Gauge | Active delta download tokens |
| `hsync_delta_temp_storage_bytes` | Gauge | Bytes used by delta temporary files |

```promql
# Delta transfer success rate
rate(hsync_delta_transfer_total{status="success"}[5m])
/
rate(hsync_delta_transfer_total[5m])

# Bytes saved per minute
rate(hsync_delta_bytes_saved[5m])
```

## See also

- [API Reference](api.md#delta-transfer) — REST endpoint details
- [Operations Guide](operations.md) — Prometheus metrics and monitoring
- [Sync Flow](sync-flow.md) — server-side synchronization flow
- [ADR 0016: Delta Transfer](https://github.com/albertsdk/hsync-common/blob/main/docs/internal/adr/0016-delta-transfer.md)
  — rationale and alternatives
- [Client Sync Flow — Server Mode](https://github.com/albertsdk/hsync-client/blob/main/docs/internal/sync-flow-server.md)
  — client-side delta transfer
- [Client Configuration → Delta Transfer](https://github.com/albertsdk/hsync-client/blob/main/docs/configuration.md#delta-transfer-rsync-style-block-sync)
  — client-side delta configuration

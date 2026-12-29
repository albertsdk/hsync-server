# HSYNC Server API Reference

Reference for the HSYNC Server REST and WebSocket APIs.

## API Overview

```mermaid
graph LR
    subgraph Public["① Public Endpoints"]
        H["GET /health"]
        T["GET /api/v1/time"]
        WS["WS .../buckets/:bucket/events/:cid"]
    end

    subgraph Auth["② Authenticated Endpoints"]
        subgraph Buckets["③ Buckets"]
            GB["GET .../buckets/:bucket"]
            CB["POST .../buckets"]
            DB["DELETE .../buckets/:bucket"]
        end

        subgraph Files["④ Files"]
            LF["GET .../buckets/:bucket/files"]
            UF["POST .../buckets/:bucket/files"]
            DF["GET .../files/download"]
            RF["DELETE .../files"]
            MV["PATCH .../files"]
            US["GET .../files/upload-status"]
            SL["POST .../buckets/:bucket/symlinks"]
        end

        subgraph Tombstones["⑤ Tombstones"]
            GT["GET .../buckets/:bucket/tombstones"]
            PT["POST .../buckets/:bucket/tombstones"]
        end

        subgraph Monitoring["⑥ Monitoring"]
            MET["GET /metrics (admin token)"]
        end
    end
```

## Authentication

All authenticated endpoints require the `Authorization` header with an account
token:

```http
Authorization: Bearer hs_<account_id>_<secret>
```

The token identifies an account with a role (`admin` or `client`) and bucket
memberships. See [Roles and Permissions](roles-and-permissions.md) for the full
access-control model. The admin endpoints (`/api/v1/admin/*`) additionally
require the `admin` role.

The web admin console authenticates with a session cookie instead of the
header: see [Admin console session](#admin-console-session).

## REST API Endpoints

> Rate limits are per-IP defaults, configurable through environment variables
> (see [README → Environment Variables](README.md#environment-variables)).

### Buckets

| Method | Endpoint | Description | Rate Limit |
|--------|----------|-------------|------------|
| `GET` | `/api/v1/buckets/{bucket}` | Get bucket information | 500/min |
| `POST` | `/api/v1/buckets?bucket={name}` | Create a new bucket | 500/min |
| `DELETE` | `/api/v1/buckets/{bucket}` | Delete a bucket with its files, memberships, sync state and preserved versions, a ghost included (admin only) | 500/min |

`POST /buckets` returns `409` when the bucket name already exists, and `403`
when the caller already owns `HSYNC_MAX_BUCKETS_PER_ACCOUNT` buckets (default
`100`; `0` = unlimited). The `409` body names the case in `reason`:
`bucket_exists` when the caller may use the bucket, `bucket_unavailable` when
another account holds it.

Bucket names are global, so a creation necessarily says whether a name is
taken, while every other route answers `404` for a missing and a foreign
bucket alike. Each `bucket_unavailable` refusal, and each upload that reaches a
foreign bucket, is charged to the account's `HSYNC_RATE_LIMIT_BUCKET_PROBE`
budget (default `10/hour`). Once it is spent, every bucket creation from the
account (`POST /buckets` or an upload to a bucket it cannot use, a free name
included) answers `429` `HSYNC-1012` with `Retry-After` until it refills; its
own buckets keep working.

`DELETE /buckets/{bucket}` removes the files, the memberships and the bucket's
sync history (causal versions and deletion markers). A bucket created later
under the same name starts with no history, so clients reconcile it from
scratch.

Only the **upload** endpoint creates a missing bucket on the fly; listing
and download answer `404` for a missing bucket, the same answer as for a caller
with no membership. Delete is admin-only (`403` for anyone else). A sync starts with the listing, so create the bucket
first (`POST /buckets` or `hsync-server admin bucket create`).

The per-account cap covers both self-service paths: `POST /buckets` and an
upload that would create a bucket (`403`). The admin CLI and
`POST /api/v1/admin/buckets` are not capped.

### Membership and Ownership

Membership endpoints are scoped to a bucket and enforce the owner/admin
permissions described in [Roles and Permissions](roles-and-permissions.md).

A non-admin caller may only grant or transfer to a `client_id`; resolving a
`name` is reserved to administrators, so an owner cannot probe account names. A
disabled account is treated like an unknown one: `POST /members` answers as
usual without creating a membership, and `POST /owner` answers `404`.

| Method | Endpoint | Description | Rate Limit |
|--------|----------|-------------|------------|
| `GET` | `/api/v1/buckets/{bucket}/members` | List members (owner/admin) | 500/min |
| `POST` | `/api/v1/buckets/{bucket}/members` | Grant membership (owner/admin) | 500/min |
| `DELETE` | `/api/v1/buckets/{bucket}/members/{client_id}` | Revoke membership (owner/admin) | 500/min |
| `POST` | `/api/v1/buckets/{bucket}/owner` | Transfer ownership or reclaim an orphan (owner/admin) | 500/min |

### Admin

Admin endpoints require the `admin` role. See
[Roles and Permissions](roles-and-permissions.md) for account and key
lifecycle.

| Method | Endpoint | Description | Rate Limit |
|--------|----------|-------------|------------|
| `GET` | `/api/v1/admin/clients` | List all accounts | 20/min |
| `POST` | `/api/v1/admin/clients` | Create an account (returns the token once) | 20/min |
| `POST` | `/api/v1/admin/clients/{client_id}/rotate-key` | Rotate an account's key | 20/min |
| `PATCH` | `/api/v1/admin/clients/{client_id}/expiry` | Set/extend/remove key expiry | 20/min |
| `PATCH` | `/api/v1/admin/clients/{client_id}/role` | Make an account an `admin` or a `client` | 20/min |
| `POST` | `/api/v1/admin/clients/{client_id}/disable` | Disable an account | 20/min |
| `POST` | `/api/v1/admin/clients/{client_id}/enable` | Re-enable an account | 20/min |
| `DELETE` | `/api/v1/admin/clients/{client_id}` | Delete an account (`?cascade=true`) | 20/min |
| `GET` | `/api/v1/admin/buckets` | List all buckets (FS ∪ membership) | 20/min |
| `POST` | `/api/v1/admin/buckets` | Create a bucket on behalf of an owner | 20/min |
| `GET` | `/api/v1/admin/buckets/{bucket}/history` | List the versions preserved for a bucket | 20/min |
| `POST` | `/api/v1/admin/buckets/{bucket}/history/{entry_id}/restore` | Restore one preserved version | 20/min |
| `POST` | `/api/v1/admin/session` | Log in to the web console: exchange an admin token for a session cookie | 20/min |
| `GET` | `/api/v1/admin/session` | Describe the current console session | 20/min |
| `DELETE` | `/api/v1/admin/session` | Log out of the web console | 20/min |
| `GET` | `/api/v1/admin/overview` | Version, uptime, served TLS certificate, disk, counts | 20/min |
| `GET` | `/api/v1/admin/config` | Every setting: value, source, how a change applies (secrets redacted) | 20/min |
| `PATCH` | `/api/v1/admin/config` | Change settings or restore their defaults | 20/min |
| `GET` | `/api/v1/admin/connections` | Live WebSocket sessions | 20/min |
| `DELETE` | `/api/v1/admin/connections/{bucket}/{cid}` | Close one WebSocket session | 20/min |
| `POST` | `/api/v1/admin/maintenance/prune-conflicts` | Delete old conflicted copies | 20/min |
| `POST` | `/api/v1/admin/maintenance/prune-backups` | Delete leftover overwrite snapshots | 20/min |
| `POST` | `/api/v1/admin/maintenance/prune-history` | Delete preserved versions past the retention bounds | 20/min |
| `GET` | `/api/v1/admin/audit` | Administrative audit trail | 20/min |
| `GET` | `/api/v1/admin/activity` | The last hour of activity samples | 20/min |

The history endpoints are the remote form of `hsync-server admin history
list|restore`, for containers and appliances with no shell (see [Operations → Preserved versions](operations.md#preserved-versions-history)):

```http
GET /api/v1/admin/buckets/BUCKET_NAME/history?limit=100&q=report
Authorization: Bearer ADMIN_TOKEN

{"bucket": "photos",
 "entries": [{"entry_id": "1700000000-1a2b3c4d5e6f",
              "path": "docs/report.txt",
              "size": 11,
              "recorded_at": 1700000000,
              "reason": "overwrite",
              "cid": null}],
 "total": 1,
 "next_cursor": null,
 "storage_bytes": 11}
```

Entries are listed newest first, `limit` (1–500, default 100) at a time; pass
`next_cursor` back as `cursor` for the next page (a malformed cursor answers
`400`). `q` keeps the paths containing that text, case ignored; `total` counts
the matching entries over every page, `storage_bytes` the whole history of the
bucket. A bucket whose directory went missing still reports what it preserved;
deleting a bucket removes its preserved versions. `POST .../{entry_id}/restore` publishes the preserved bytes at the
path the entry records and answers `200` with `status` (`restored` or
`unchanged`), `path` and `size`. An occupied path answers `409`: retry with the
body `{"overwrite": true}`, which preserves the content being replaced first. A
copy that no longer matches its recorded checksum also answers `409` and is
never published. An unknown entry or bucket answers `404`, a failed write
`500`.

#### Operator views and maintenance

`GET /api/v1/admin/overview` answers what an operator checks first:

```json
{"version": "1.2.6", "started_at": 1700000000, "uptime_seconds": 3600,
 "tls": {"enabled": true, "fingerprint": "sha256:...", "not_valid_after": 2331000000},
 "disk": {"total_bytes": 500000000000, "free_bytes": 120000000000, "reserve_bytes": 524288000},
 "accounts": {"total": 4, "active": 3, "admins": 1},
 "buckets": 2, "connections": 3, "history_bytes": 1048576}
```

`accounts.admins` counts the active admin accounts.

`tls` describes the certificate the running process serves, which is what
clients pin; after `admin tls rotate` it changes only once the server restarts.
`disk` is `null` when the buckets volume cannot be read.

`GET /api/v1/admin/config` returns `{"entries": [...], "restart_required": bool}`.
Each entry describes one `HSYNC_*` setting, grouped and in display order:

| Field | Meaning |
| --- | --- |
| `name`, `description` | The environment variable and what it does |
| `group` | `network`, `security`, `tls`, `storage`, `transfers`, `rate_limits`, `websocket`, `logging` or `development` |
| `kind` | `boolean`, `integer`, `number`, `bytes` (an integer byte count), `string`, `choice` (one of `choices`) or `secret`; `minimum`/`maximum` bound numbers |
| `value`, `default` | Configured and default value |
| `source` | `environment` (environment or env-file), `console` (saved through this API) or `default` |
| `fixed` | A critical setting, changed only in the environment |
| `editable` | Not fixed and not set by the environment |
| `apply` | `live` (in effect at once) or `restart` (from the next start) |
| `pending_restart`, `running_value` | A `restart` setting whose configured value differs from the one the process runs with, and that value |

Secrets are reported as `"<redacted>"` (or `null` when unset), never in clear.

`PATCH /api/v1/admin/config` takes `{"values": {"HSYNC_MAX_CONCURRENT_DOWNLOADS": 8,
"HSYNC_DELTA_ENABLED": null}}`: a value sets the setting, `null` restores its
default. The change is all or nothing and answers with the new view. A refused
change answers `400` with a message per setting in `details.fields`: the
setting is unknown, fixed, set by the environment, or the value is not valid.
The values are stored in `<state_dir>/settings.json`, which the server reads
after the environment and before the defaults.

`GET /api/v1/admin/activity` returns the last hour of activity, one sample
every `interval_seconds` (30), oldest first:

```json
{"interval_seconds": 30,
 "samples": [{"at": 1700000030, "connections": 3, "requests": 42, "errors": 0,
              "free_bytes": 120000000000}]}
```

`connections` is the number of live WebSocket sessions at `at`; `requests` and
`errors` count the sync API requests answered in the interval that ends at
`at`, and those answered with a 5xx. Admin API, console and health requests are
not counted. The samples live in memory, so a restart starts a new hour; for
long-term monitoring scrape `/metrics`.

`GET /api/v1/admin/connections` lists the live WebSocket sessions (`cid`,
`bucket`, `account_id`, `account_name`, `device_name`, `address`,
`connected_at`). `device_name` is the name the device declares for itself: two
devices may share one, so identify a session by its `cid`.
`DELETE /api/v1/admin/connections/{bucket}/{cid}` closes one with code `1012`,
so the client reconnects; to keep an account out, disable it instead. An
unknown session answers `404`.

The maintenance endpoints run the same cleanup as `hsync-server admin
maintenance` and `admin history prune`, and **default to a dry run**: they
delete only when the body says `"dry_run": false`.

```http
POST /api/v1/admin/maintenance/prune-conflicts
{"older_than_days": 30, "bucket": "photos", "dry_run": false}

{"dry_run": false, "count": 1,
 "paths": [{"bucket": "photos", "path": "docs/a_conflicted_copy_20200101T000000Z_cid1.txt"}]}
```

`prune-backups` takes the same body and answers the same shape. Without
`bucket` they sweep every bucket; a malformed name answers `400`, a missing
bucket `404`. `prune-history` takes `bucket`, `older_than_days` and `max_bytes`
(each optional, defaulting to the retention policy; `max_bytes: 0` applies the
age bound only) and answers `{"dry_run", "removed", "freed_bytes",
"storage_bytes"}`.

`GET /api/v1/admin/audit?limit=100&before=ID` pages through the audit trail,
newest first. It records every `POST`, `PATCH`, `PUT` and `DELETE` to
`/api/v1/admin/*`, including refused console logins, and every bucket,
membership or ownership change made by an `admin` account, whatever the
outcome:

```json
{"entries": [{"id": 42, "at": 1700000000, "actor_id": "...", "actor_name": "admin",
              "via": "session", "method": "POST", "path": "/api/v1/admin/clients",
              "detail": "name=laptop role=client",
              "status": 201, "address": "10.0.0.5"}],
 "next_before": 42}
```

Request bodies are never recorded. `detail` names what the body asked, without
secrets: `dry run` or `delete` with the bucket and bounds of a maintenance
request, the `settings=` a configuration change named, the account and role of
a new account, the target of a membership or ownership change; it is `null`
when there is nothing to add to the path.

`via` is `token` or `session`, or `null` when no token was recognised. A console login is recorded with `via` `token` and the account that sent the token, whether it was granted or refused.
`next_before` is set only when older entries follow, so the last page never
comes back empty. Request bodies are never
recorded. The trail keeps the most recent 10,000 entries and survives the
deletion of the accounts it names. Changes made with the `hsync-server admin`
CLI act on the files directly and are not part of it.

#### Admin console session

The web admin console never keeps the admin token. It logs in once:

```http
POST /api/v1/admin/session
Content-Type: application/json

{"token": "hs_<account_id>_<secret>"}
```

A valid `admin` token answers `201` with the session and sets the
`hsync_admin_session` cookie (`HttpOnly`, `Secure`, `SameSite=Strict`):

```json
{"account_id": "...", "account_name": "admin",
 "csrf_token": "...", "expires_at": 1700043200, "idle_timeout_seconds": 1800}
```

While the session lives, the cookie authenticates every endpoint that accepts
a Bearer token; a request that sends a Bearer token is authenticated by the
token instead. A `POST`, `PATCH`, `PUT` or `DELETE` authenticated by the cookie
must also send `X-HSYNC-CSRF: <csrf_token>`, or it gets `403`.
`GET /api/v1/admin/session` returns the same body, so a reloaded page recovers
its CSRF token.

- A session ends after 30 minutes without requests, 12 hours after login, on
  logout (`DELETE`, `204`), and when the server restarts. Logout always answers
  `204` and clears the cookie, also for a session that already ended; a live
  session must send its CSRF token to end. A request that sends
  `X-HSYNC-Background: 1` does not count: the console marks so the refreshes
  it makes on its own while nobody uses it.
- It also ends at the first request after its account is disabled, deleted or
  demoted, or its key is rotated or expires: that request gets `401`.
- Login and every cookie request are accepted only from
  `HSYNC_ADMIN_ALLOWED_NETWORKS`, or from loopback when that list is empty;
  elsewhere they get `403`. A failed login counts against the same budget as a
  failed token verification (`HSYNC_RATE_LIMIT_AUTH`).
- A `client` token answers `403`, and so does the previous key of a rotation
  during its grace period: log in with the new key. An invalid token answers
  `401`.

### Files

| Method | Endpoint | Description | Rate Limit |
|--------|----------|-------------|------------|
| `GET` | `/api/v1/buckets/{bucket}/files` | List files in bucket | 500/min |
| `POST` | `/api/v1/buckets/{bucket}/files` | Upload a file (resumable) | 200/min |
| `GET` | `/api/v1/buckets/{bucket}/files/download?filename={path}` | Download a file | 1000/min |
| `GET` | `/api/v1/buckets/{bucket}/files/upload-status?filename={path}` | Check resumable-upload status (offset) | 500/min |
| `PATCH` | `/api/v1/buckets/{bucket}/files/permissions?filename={path}&permissions={octal}` | Update a file's permissions only (no content upload) | 500/min |
| `PATCH` | `/api/v1/buckets/{bucket}/files?src={path}&dst={path}` | Move/rename a file or directory (no content upload) | 500/min |
| `GET` | `/api/v1/buckets/{bucket}/dirs` | List directory permissions in the bucket | 500/min |
| `DELETE` | `/api/v1/buckets/{bucket}/files` | Delete a file or the symbolic link itself, including a dangling link; a directory is refused (400) | 500/min |

> A download is served as-is, or zstd-compressed (`Content-Encoding: zstd`)
> when the file is eligible; it is never gzip-compressed. A compressed body has
> no `Content-Length` and carries `X-Uncompressed-Size`. A `Range` request is
> always answered with raw bytes and `Accept-Ranges: bytes`.

#### Moving a file (`PATCH …/files`)

Moves the server's copy of a file renamed offline, instead of a delete plus a
full re-upload. The p2p master exposes the same contract.

Query parameters:

| Parameter | Meaning |
|-----------|---------|
| `src` | Bucket-relative path of the existing entry (required) |
| `dst` | Bucket-relative destination; must not exist (required) |
| `cid` | Originator client id, used to attribute the broadcast |
| `expected_sha256` | Optional guard: the move is refused unless the current content still hashes to this value |
| `mtime`, `permissions` | Optional local metadata applied to the destination, so the move converges what an upload would have carried |

Responses: `200` with `{info, file, version}` (the destination entry and the
causal version the caller must record as its new merge base), `404` when the
source is missing, `409` when the destination exists or the checksum guard
fails, `400` for an unsafe path, a symlink, or a directory holding a relative link
that would point outside the bucket from its new location, `500` when the
filesystem refuses the move (the source is left intact).

The vacated path gets a deletion marker so offline peers do not resurrect it,
and the version clock travels unchanged to the new path. Connected peers
receive a `renamed` event and apply it as a local move. After a server restart,
HSYNC finishes the bookkeeping for a move that already reached disk. If both
paths were changed externally and the server cannot identify the moved entry,
inspect both paths before resuming service.

### Presence

| Method | Endpoint | Description | Rate Limit |
|--------|----------|-------------|------------|
| `GET` | `/api/v1/buckets/{bucket}/presence` | Group presence: `{connected, total}` clients (non-admin members, self included) | 500/min |

The same pair is pushed to connected clients as a WebSocket `presence` frame
on every join and leave.

### Tombstones

Deletion markers let peers that were offline at deletion time avoid resurrecting
files during a full reconciliation.

| Method | Endpoint | Description | Rate Limit |
|--------|----------|-------------|------------|
| `GET` | `/api/v1/buckets/{bucket}/tombstones` | List deletion markers for a bucket | 500/min |
| `POST` | `/api/v1/buckets/{bucket}/tombstones` | Merge deletion markers pushed by a peer | 500/min |

### Early-Transfer Sessions

A client sends a new file while an application is still writing it, then asks
the server to verify and publish it. The client needs the `early_transfer`
capability from the WebSocket handshake; request and response bodies are in the
[protocol reference](https://github.com/albertsdk/hsync-common/blob/main/docs/protocol.md).

| Method | Endpoint | Description | Rate Limit |
|--------|----------|-------------|------------|
| `POST` | `/api/v1/buckets/{bucket}/files/streams?cid={cid}` | Open a session for a path that does not exist | 1200/min |
| `PUT` | `/api/v1/buckets/{bucket}/files/streams/{stream_id}/blocks?cid={cid}&offset={offset}&size={size}&compressed={bool}` | Store consecutive 4 MiB blocks (at most 16 MiB), raw or as one zstd frame | 1200/min |
| `GET` | `/api/v1/buckets/{bucket}/files/streams/{stream_id}?cid={cid}` | Received length; renews the lease | 1200/min |
| `POST` | `/api/v1/buckets/{bucket}/files/streams/{stream_id}/commit?cid={cid}` | Verify the SHA-256 and publish; answers like an upload | 1200/min |
| `DELETE` | `/api/v1/buckets/{bucket}/files/streams/{stream_id}?cid={cid}` | Discard the session | 1200/min |

Until the commit the file is not listed, announced or downloadable. A commit
only creates: when the path exists by then, or its version loses the
arbitration, the answer is `409` and the client uploads the file in the ordinary
way. A session ends after 120 seconds without requests, after a commit (accepted
or refused) and when the server restarts; an ended or foreign session answers
`404`. Received bytes count towards the owner's storage quota, and the size
limit, the quota and the free space are checked on every write.

Other devices can copy the blocks before the commit. The server announces the
open sessions of a bucket on the WebSocket of every client that advertises
`early_download`, except the one that sends the file (`stream_open`,
`stream_progress`, `stream_closed` frames). The announced `read_id` gives read
access only:

| Method | Endpoint | Description | Rate Limit |
|--------|----------|-------------|------------|
| `GET` | `/api/v1/buckets/{bucket}/files/stream-reads/{read_id}/blocks?offset={offset}` | Received whole blocks from `offset` (at most 16 MiB); `204` when there are none yet | 1200/min |
| `GET` | `/api/v1/buckets/{bucket}/files/stream-reads/{read_id}/manifest` | After the commit, for 15 minutes: size, SHA-256 and the SHA-256 of every block; `409` while the session is open | 1200/min |

An ordinary upload is announced in the same way while it arrives, when it is a new
file of at least 64 MiB, sent uncompressed with its `size` before the
file part, and another connected device reads early.

Both need read permission on the bucket. Above four reads at the same time the
answer is `503` with `Retry-After`.

### Delta Transfer

Rsync-style block-level transfer: only the changed blocks of a file are sent.

| Method | Endpoint | Description | Rate Limit |
|--------|----------|-------------|------------|
| `GET` | `/api/v1/buckets/{bucket}/files/delta/signatures?path={path}` | Get block signatures of a file (for upload delta) | 100/min |
| `POST` | `/api/v1/buckets/{bucket}/files/delta/signatures` | Match client signatures against server file (for download delta) | 100/min |
| `POST` | `/api/v1/buckets/{bucket}/files/delta/apply` | Apply a computed delta to update a file | 100/min |
| `GET` | `/api/v1/buckets/{bucket}/files/delta/data/{token}` | Download literal payload for a delta operation | 100/min |

**Concurrency**: delta applies on the same file are serialized. A later apply
receives `409` if the base file has changed, and retries with fresh signatures.

See [Delta Transfer Guide](delta-transfer.md) for detailed usage examples and
best practices.

### Symlinks

Symlinks are replicated as links: the (path, target) pair travels the sync
channel (WS `symlink` event or `POST /symlinks`) and the receiver recreates the
link. Behaviour per operation:

| Method | Endpoint | Description | Rate Limit |
|--------|----------|-------------|------------|
| `POST` | `/api/v1/buckets/{bucket}/symlinks?path={path}&target={target}&cid={cid}` | Create or update a symlink entry | 500/min |

> `path` is the bucket-relative link location, `target` is what it points to.
> A target escaping the bucket is rejected; an existing file or link at `path`
> is replaced (a non-empty directory is refused).

| Operation | Behaviour |
|-----------|-----------|
| List (`GET /files`) | A symlink whose target stays inside the bucket is listed; one that escapes it is skipped. |
| Download (`GET /files/download`) | A symlink whose target stays inside the bucket is served transparently; one that escapes it is refused with `400`. |
| Delete (`DELETE /files`) | Removes the **link**, never its target, dangling links included. The `deleted` WebSocket event follows the same rule. |
| Create/update (`POST /symlinks`, WS event) | Recreates the **link**; a target escaping the bucket is rejected. |
| Delta apply (`POST /delta/apply`) | Refuses symlink paths with `400`. |

### Monitoring & Sync

| Method | Endpoint | Description | Auth |
|--------|----------|-------------|------|
| `GET` | `/health` | Health check (empty `200 OK`). `?size=N` returns N bytes (at most 256 KB) for a throughput probe; such probes are limited to 10 per minute per client network, then `429` | No |
| `GET` | `/metrics` | Prometheus metrics | Yes (admin) |
| `GET` | `/api/v1/time` | The server's clock anchor for group-wide clock sync (see [Clock sync](#clock-sync)) | No |

### Clock sync

`GET /api/v1/time` answers the body shared by every HSYNC time authority (the
sync server, or the elected p2p master in a LAN group):

```json
{
  "timestamp": 1767225600.125,
  "reference": "server",
  "uncertainty_s": null,
  "age_s": null
}
```

`timestamp` is the answering node's clock in Unix epoch seconds. `reference`
names what anchors that clock (`server`, `local`, `ntp`, `rendezvous`, or `null`
when it has none); `uncertainty_s` and `age_s` are the measurement error and its
age, present only for `ntp` and `rendezvous`. The server is the reference by
definition: it answers `server` with both fields `null`. A p2p master with no
external anchor answers `local`. Clients estimate their offset from their own
round trip and never trust this value alone.

The response schema is in `hsync-common/hsync_common/protocol/rest/openapi.json`.

## Request/Response Examples

### Upload File

```http
POST /api/v1/buckets/mybucket/files HTTP/1.1
Authorization: Bearer hs_<account_id>_<secret>
Content-Type: multipart/form-data

cid=Client123
file=@document.pdf
path=documents/
ctime=2024-01-15T10:30:00Z
mtime=2024-01-15T10:30:00Z
sha256sum=bb25b1c2b2a7427401c823a90904a759e2bd7425205b0702bca5e27e937e7cff
permissions=-rw-rw-r--
vclock={"Client123":{"counter":1}}
version_id=a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6
corrected_mtime=1737072000
```

> `sha256sum` is **required**: a mismatch with the received bytes is rejected
> with `400`. The resumable fields `offset` and `size` default to `0` and must be
> non-negative integers (otherwise `422`). Compressed uploads (`compressed=true`)
> must declare the real file `size`.
>
> Internal sync filenames (`.hsyncignore`, `.hsyncfolder`, `.hsyncstate`,
> `.hsynctombstones`, `*.hsync-part`) are rejected. `path` and `filename` must stay
> inside the bucket (no `..`, absolute paths or backslashes) and be storable on
> every supported device: a filename containing `< > : " / \ | ? *` or a
> control character, a trailing dot or space, a reserved name such as `CON`, or
> a name longer than 255 UTF-8 bytes is refused with `400` (`HSYNC-1007`). The
> server never renames an upload.

**Response (201 Created):**
```json
{
  "info": "File uploaded successfully",
  "file": "mybucket/documents/document.pdf",
  "resolution": "accepted",
  "version": {
    "vclock": {"Client123": 1, "Client456": 1},
    "corrected_mtime": 1737072000
  }
}
```

> `resolution` is `"accepted"` (causally ahead) or `"accepted_conflict_won"`
> (concurrent divergence won by the incoming content). A concurrent conflict is
> decided by the most recent offset-corrected `corrected_mtime` when the two
> differ by more than one second, otherwise by SHA-256; the losing bytes are
> kept as a `_conflicted_copy_<timestamp>_<cid>` sibling. `version` echoes the
> recorded causal version so the uploader can mirror it. `vclock`, `version_id`
> and `corrected_mtime` are optional; a malformed `vclock` is treated as absent
> and a `corrected_mtime` more than 300 s in the future is clamped.

### List Files

```http
GET /api/v1/buckets/mybucket/files HTTP/1.1
Authorization: Bearer hs_<account_id>_<secret>
```

**Response (200 OK):**
```json
[
  {
    "filepath": "documents/file1.txt",
    "name": "file1.txt",
    "size": 1024,
    "mtime": "2024-01-15T10:30:00Z",
    "ctime": "2024-01-15T10:00:00Z",
    "sha256sum": "bb25b1c2b2a7427401c823a90904a759e2bd7425205b0702bca5e27e937e7cff",
    "permissions": "-rw-rw-r--",
    "version": {
      "vclock": {"Client123": 3},
      "version_id": "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6",
      "origin_cid": "Client123",
      "ts": 1737072000,
      "corrected_mtime": 1737072000
    }
  }
]
```

> **Note**: when an identical file already exists (same SHA-256), the upload
> endpoint answers `409` with `{"info": "File already present", ...}`. If only
> the permissions or mtime differ, they are applied and it answers `200` with
> `{"info": "Permissions updated", ...}`.
>
> **Causal upload outcomes (`409`):** the server compares every upload with its
> stored version of the path:
>
> - `{"error": "HSYNC-4005", "resolution": "superseded", ...}`: the upload is a
>   stale ancestor of the stored version. It is rejected and nothing is lost.
> - `{"error": "HSYNC-4006", "resolution": "conflict_lost", ...}`: concurrent
>   divergence won by the stored version (same tie-break as above). The incoming
>   bytes are kept as a `_conflicted_copy_` sibling; the client should download
>   the winner.

### Upload Status (resumable uploads)

```http
GET /api/v1/buckets/mybucket/files/upload-status?filename=documents/big.iso&sha256sum=...&size=1048576 HTTP/1.1
Authorization: Bearer hs_<account_id>_<secret>
```

**Response (200 OK):**
```json
{
  "status": "resumable",
  "offset": 524288,
  "message": "Can resume from byte 524288"
}
```

`status` is one of `new`, `resumable`, or `complete`. The client resumes the
upload from `offset` bytes.

### Tombstones

```http
GET /api/v1/buckets/mybucket/tombstones HTTP/1.1
Authorization: Bearer hs_<account_id>_<secret>
```

**Response (200 OK):** mapping of hashed bucket-relative path → deletion marker.
```json
{
  "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08": {
    "sha256": "bb25b1c2b2a7427401c823a90904a759e2bd7425205b0702bca5e27e937e7cff",
    "version_id": "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6",
    "origin_cid": "TestClientX1234567890",
    "ts": 1737000000,
    "vclock": {"TestClientX1234567890": 3}
  }
}
```

`POST` the same marker shape (`{"sha256", "version_id", "origin_cid", "ts",
"vclock"}`) to merge markers pushed by a peer. Causal dominance decides, not the
deletion timestamp.

### Server Time

```http
GET /api/v1/time HTTP/1.1
```

**Response (200 OK):**
```json
{
  "timestamp": 1737000000.123,
  "reference": "server",
  "uncertainty_s": null,
  "age_s": null
}
```

See [Clock sync](#clock-sync) for the fields.

## WebSocket API

### Endpoint

```text
ws(s)://host:9753/api/v1/buckets/{bucket}/events/{cid}
```

> Use `wss://` when the server is behind TLS. The client upgrades to `wss://`
> when the server URL uses `https://`.

### Authentication Flow

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server

    C->>S: ① WebSocket Connect
    S->>C: ② Connection Accepted
    C->>S: ③ {"type": "auth", "token", "label", "app_version", "protocol_version", "capabilities"}
    alt ④a Valid token + matching protocol
        S->>C: ⑤ {"type": "auth", "status": "ok", "protocol_version", "app_version", "capabilities"}
        Note over C,S: ⑥ Client is now authenticated
    else ④b Invalid token
        S->>C: Close (4003: Invalid API key)
    else ④c Protocol mismatch
        S->>C: {"type": "auth", "status": "error", "error": "protocol_incompatible", ...} + Close (4002)
    else ④d Missing or malformed device name
        S->>C: {"type": "auth", "status": "error", "error": "invalid_label", ...} + Close (4000)
    end
```

The first frame must be `{"type": "auth", "token": "<account_token>",
"label": "<device name>", "app_version": "...", "protocol_version":
"<peer protocol>", "capabilities": [...]}`. `label` is required: 1 to 64
characters, without surrounding whitespace, control or invisible characters.
Administrators see it next to the session; other clients do not. On a
`protocol_version` mismatch or an invalid `label` the server sends an
`auth`/`error` reply and closes. Otherwise it answers with its own `protocol_version`,
`app_version` and `capabilities` (compression, delta, tombstones,
vector_clocks); both sides use the intersection.

**WebSocket close codes:**

| Code | Meaning |
|------|---------|
| `4000` | Invalid client ID, bucket name or device name; connection replaced by a newer one |
| `4001` | Invalid auth message (first frame was not a valid `auth` message) |
| `4002` | Version incompatible (client/server protocol mismatch) |
| `4003` | Invalid token / authentication failed (invalid, disabled, expired, revoked) |
| `4004` | Heartbeat timeout (no pong received within the timeout window) |
| `4008` | Authentication timeout (no auth frame within the timeout window) |
| `4009` | Bucket not found / no access (indistinguishable) |
| `1013` | Try again later: connection limit reached (global or per-IP cap), too many pending handshakes, or the failed-authentication budget (`HSYNC-1011`) exhausted |

### Event Types

| Event | Description | Payload |
|-------|-------------|---------|
| `added` | File/directory created | `src: File\|Dir` |
| `modified` | File/directory modified | `src: File\|Dir` |
| `renamed` | File/directory renamed | `src: File\|Dir, dst: File\|Dir` |
| `deleted` | File/directory deleted | `src: File\|Dir` |
| `symlink` | Symbolic link created | `src: Symlink` |

A file `renamed` onto an existing path is refused and not broadcast, as in
`PATCH …/files`: send a deletion and an upload instead. A `deleted` file may name
the version it removed (`sha256sum` and `version`). If the bucket holds different
content that this version does not cover, the file is kept and nothing is
broadcast.

A `deleted` directory must carry `files`, the entries its sender knew under it
(`filepath`, `sha256sum`, `version`; possibly empty), and is refused without it.
The server deletes what that list covers. Unlisted or newer files stay with
their parent directories: the broadcast names only what is gone, and each file
that stays is announced again as `added` to every client, the sender included.
A list too large for one frame is sent as single file deletions followed by the
directory with the remaining entries.

> With the `vector_clocks` capability, file payloads carry an optional
> `version` field (`vclock`, `version_id`, `origin_cid`, `ts`,
> `corrected_mtime`), as in the `/files` listing.

### Event Message Format

```json
{
  "cid": "TestClientX1234567890",
  "bucket": "mybucket",
  "name": "added",
  "src": {
    "type": "file",
    "filepath": "documents/file.txt",
    "name": "file.txt",
    "size": 1024,
    "mtime": "2024-01-15T10:30:00Z",
    "sha256sum": "bb25b1c2b2a7427401c823a90904a759e2bd7425205b0702bca5e27e937e7cff"
  }
}
```

## Error Responses

### HTTP Status Codes

| Status | Description |
|--------|-------------|
| 400 | Bad Request - Invalid parameters or validation error |
| 401 | Unauthorized - Missing, empty or invalid token. Transfer bodies (`multipart/form-data`, the delta signature batch and the blocks of a transfer session) are authenticated before the body is read |
| 403 | Forbidden - Insufficient permissions (non-admin on `/admin` or `/metrics`, an admin token from outside `HSYNC_ADMIN_ALLOWED_NETWORKS`, member on an administrative operation), or the owner's storage quota `HSYNC_MAX_STORAGE_PER_ACCOUNT` would be exceeded (`HSYNC-3006`) |
| 404 | Not Found - Resource not found or inaccessible (indistinguishable) |
| 409 | Conflict — file already present (same SHA-256), stale upload (`superseded`), tie-break loser (`conflict_lost`), delta base changed, a write into a tree a peer is currently deleting (`Path is being deleted`), a `cid` in use by another account's session, or an auth conflict (name taken, last admin, self-target) |
| 408 | Request Timeout - A request body made no progress within `HSYNC_BODY_STALL_TIMEOUT_SECONDS` (`HSYNC-1009`) |
| 413 | Payload Too Large - Request body exceeds the applicable cap (`HSYNC_MAX_REQUEST_BODY_SIZE`, or `HSYNC_MAX_METADATA_REQUEST_BODY_SIZE` for a body that carries no transfer) |
| 503 | Service Unavailable - The transfer or download budget (`HSYNC_MAX_IN_FLIGHT_BODIES`, `HSYNC_MAX_CONCURRENT_DOWNLOADS`) is exhausted; retry after the `Retry-After` delay |
| 426 | Upgrade Required - The request sent an `X-Protocol-Version` the server does not speak |
| 422 | Unprocessable Entity - Request body validation failed |
| 429 | Too Many Requests - Rate limit exceeded, including the failed-verification budget `HSYNC_RATE_LIMIT_AUTH` (`HSYNC-1011`); retry after `Retry-After` |
| 500 | Internal Server Error |
| 507 | Insufficient Storage - Not enough free disk space for an upload or delta apply, or the storage filled during any write (full disk, exhausted quota, full state database) |

### Error Response Format

Errors follow this JSON format:

```json
{
  "error": "HSYNC-1001",
  "message": "Human-readable error description",
  "details": {
    "field": "additional context"
  }
}
```

Every answer under `/api/v1/admin/` carries `Cache-Control: no-store`: they
hold one-time tokens, the console's CSRF token and the server's configuration.
A `role` outside `admin` and `client` is refused by the request schema (`422`).

An admin or membership refusal names its cause in `details.reason`, a stable
slug the web console translates (the English `message` is for people reading
the raw answer), with any count it mentions alongside:

```json
{"error": "HSYNC-3004", "message": "Account owns 2 bucket(s). Transfer ownership or use cascade=true.",
 "details": {"reason": "owns_buckets", "owned": 2}}
```

| `reason` | Status | Cause |
|----------|--------|-------|
| `self_action` | 409 | The caller's own account: disable, delete, change role; or a member grant/transfer to oneself |
| `last_admin` | 409 | No other active admin with an unexpired key would be left |
| `builtin_admin` | 409 | The built-in admin is deleted or made a client |
| `owns_buckets` | 409 | The account owns buckets (`owned`) and `cascade` is not set |
| `name_taken` | 409 | An account with that name exists |
| `bucket_exists` | 409 | A bucket with that name exists (and, on `POST /buckets`, the caller may use it) |
| `bucket_unavailable` | 409 | `POST /buckets`: another account holds that bucket name |
| `target_disabled` | 409 | The target account is disabled |
| `already_owner`, `already_member` | 409 | The target already has that membership |
| `owner_not_revocable` | 409 | The owner's membership is revoked without a transfer |
| `has_owner` | 409 | An orphan reclaim on a bucket that has an owner |
| `concurrent_change` | 409 | The ownership changed during the request |
| `path_occupied`, `history_damaged` | 409 | A history restore onto an occupied path, or from a copy that no longer matches |
| `invalid_expiry` | 400 | `expires_at` is malformed, lacks a timezone or is not in the future; `valid_days` exceeds 36500; or a set-expiry body names none of `expires_at`, `valid_days`, `none` |
| `invalid_grace` | 400 | `grace_seconds` exceeds 36500 days |
| `invalid_name` | 400 | A new account's name is not 1-64 letters, digits, `.`, `_` or `-`, starting with a letter or digit |
| `account_not_found`, `bucket_not_found`, `connection_not_found`, `history_entry_not_found`, `not_a_member` | 404 | The target does not exist |

> **Exception: the delta-transfer endpoints** (`/files/delta/*`) return
> `{"detail": ...}` bodies for their own failures (`404 {"detail": "Not Found"}`
> when the feature is disabled, `409 {"detail": "base_file_changed", ...}` on a
> base race, `422 {"detail": "<reason>"}` on invalid instructions or a failed
> reconstruction). Shared errors (invalid bucket or path, checksum, not found,
> superseded, conflict-lost) keep the `HSYNC-XXXX` format.

### Error Codes Reference

Errors are categorized by prefix:

| Prefix | Category | Description |
|--------|----------|-------------|
| `HSYNC-1XXX` | Validation | Invalid input data |
| `HSYNC-2XXX` | Not Found | Resource does not exist |
| `HSYNC-3XXX` | Authentication | Auth/authorization failures |
| `HSYNC-4XXX` | File Operations | File operation failures |
| `HSYNC-5XXX` | Server | Internal server errors |

#### Validation Errors (1XXX)

| Code | Description |
|------|-------------|
| `HSYNC-1000` | Generic validation error |
| `HSYNC-1001` | Bucket name contains invalid characters |
| `HSYNC-1002` | Path is invalid or contains traversal |
| `HSYNC-1003` | Permission format is invalid |
| `HSYNC-1005` | SHA-256 checksum verification failed |
| `HSYNC-1006` | File exceeds maximum allowed size |
| `HSYNC-1007` | Filename is invalid or reserved |

#### Transport-level responses

Admission refusals, returned before the request is processed:

| Code | Status | Description |
|------|--------|-------------|
| `HSYNC-1008` | 503 | Too many downloads in flight (`HSYNC_MAX_CONCURRENT_DOWNLOADS`); retry after `Retry-After` |
| `HSYNC-1009` | 408 | A body receive made no progress within `HSYNC_BODY_STALL_TIMEOUT_SECONDS` |
| `HSYNC-1011` | 429 | The client network spent its `HSYNC_RATE_LIMIT_AUTH` failed token verifications; retry after `Retry-After` |
| `HSYNC-1012` | 429 | The account spent its `HSYNC_RATE_LIMIT_BUCKET_PROBE` budget of bucket names held by other accounts; bucket creation waits for `Retry-After` |
| `HSYNC-1013` | 429 | The account or the bucket holds too many open transfer sessions; retry after `Retry-After` |
| `HSYNC-1014` | 409 | Another request is using the transfer session; retry after `Retry-After` |
| `HSYNC-1015` | 503 | Too many devices read uncommitted blocks at the same time; retry after `Retry-After` |

The body-cap and in-flight-budget middleware answers reuse `HSYNC-1006` and
`HSYNC-1007` respectively.

#### Resource Not Found Errors (2XXX)

| Code | Description |
|------|-------------|
| `HSYNC-2000` | Generic resource not found |
| `HSYNC-2001` | Bucket does not exist (or is inaccessible) |
| `HSYNC-2002` | File does not exist |

#### Authentication Errors (3XXX)

| Code | Description |
|------|-------------|
| `HSYNC-3000` | Generic authentication failure |
| `HSYNC-3001` | Token is invalid |
| `HSYNC-3002` | Token was not provided |
| `HSYNC-3003` | Authenticated but not permitted |
| `HSYNC-3004` | Auth conflict (name taken, last admin, self-target, target already owner/member) |
| `HSYNC-3005` | The account already owns its maximum number of buckets |
| `HSYNC-3006` | The write would take the bucket owner's buckets past `HSYNC_MAX_STORAGE_PER_ACCOUNT` |

#### File Operation Errors (4XXX)

| Code | Description |
|------|-------------|
| `HSYNC-4000` | Generic file operation failure |
| `HSYNC-4001` | File upload failed |
| `HSYNC-4003` | File deletion failed |
| `HSYNC-4004` | Insufficient storage space on server, foreseen before a write or met during one |
| `HSYNC-4005` | Upload causally dominated by the stored version (stale) |
| `HSYNC-4006` | Upload lost the deterministic tie-break; content preserved as conflicted copy |

#### Server Errors (5XXX)

| Code | Description |
|------|-------------|
| `HSYNC-5000` | Unexpected internal error |

### Example Error Responses

**Invalid Token (401):**
```json
{
  "error": "HSYNC-3001",
  "message": "Invalid API key"
}
```

**Bucket Not Found (404):**
```json
{
  "error": "HSYNC-2001",
  "message": "Bucket not found",
  "details": {
    "bucket": "nonexistent-bucket"
  }
}
```

**Validation Error (422):**
```json
{
  "error": "HSYNC-1000",
  "message": "Validation error"
}
```

Field-level detail is written to the server log, not returned.

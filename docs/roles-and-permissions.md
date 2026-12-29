# HSYNC Server — Roles, Permissions and Bucket Management

This guide describes the HSYNC Server access-control model: the account roles
and bucket memberships, what each can do, global bucket settings,
authentication-key management, and the admin CLI.

> **Terminology.** An "account" is an authenticated identity holding a token
> `hs_<id>_<secret>` (also called an API key). A "client" is a device that uses
> an account.

---

## Table of Contents

- [Role Model](#role-model)
- [Permission Matrix](#permission-matrix)
- [Role Details](#role-details)
- [Hierarchy and Integrity Rules](#hierarchy-and-integrity-rules)
- [Bucket Property Management](#bucket-property-management)
- [Authentication-Key Management](#authentication-key-management)
- [CLI Tools](#cli-tools)
- [REST API](#rest-api) — links to the API reference
- [Security Guarantees](#security-guarantees)

---

## Role Model

An account has **exactly one role**, `admin` or `client`, fixed at creation.
Bucket access comes from **membership**: a `client` account can be the `owner`
of some buckets, a `member` of others, or unrelated to a bucket.

| Role | Scope | Nature |
|---|---|---|
| `admin` | **Global** (the whole installation) | Server administrator |
| `owner` | **Per-bucket** (exactly one per bucket) | Owner of a specific bucket |
| `member` | **Per-bucket** (zero or more) | Data access to a bucket |

- An admin is **not automatically an owner**: the admin role grants access to
  all buckets, but ownership (relevant for cascade delete and transfer) still
  belongs to a specific account.
- Owner and member have identical data access. Only the owner (besides the
  admin) can change membership and transfer ownership.

---

## Permission Matrix

| Action | admin | owner | member | Others / nonexistent |
|---|---|---|---|---|
| Read/write/sync bucket data (REST + WS) | ✅ | ✅ | ✅ | 404 / WS 4009 |
| Create a bucket (`POST /buckets`) | ✅ (becomes owner) | — | — | ✅ (becomes owner); name taken → 409 |
| Delete a bucket (`DELETE /buckets/{b}`) | ✅ | ❌ 403 | ❌ 403 | 403 |
| List members (`GET .../members`) | ✅ 200 | ✅ 200 | ❌ 403 | 404 |
| Grant/revoke membership | ✅ (any bucket) | ✅ (own bucket) | ❌ 403 | 404 |
| Transfer ownership / reclaim orphan | ✅ (any bucket) | ✅ (own bucket) | ❌ 403 | 404 |
| `/admin/*` endpoints (accounts, inventory) | ✅ | ❌ 403 | ❌ 403 | 403 (authenticated non-admin) / 401 (unauthenticated) |

### Anti-enumeration

A **non-member** and a **nonexistent bucket** get the same response, `404`
(REST) or close code `4009` (WebSocket), so bucket existence does not leak. A
**member** attempting an administrative operation gets `403`. An invalid,
disabled or expired token always gets `401` (REST) or `4003` (WS),
indistinguishable from a nonexistent account.

---

## Role Details

### Administrator (`admin`)

Manages all accounts (including other admins), reads, writes and syncs all
buckets, deletes any bucket, grants/revokes membership and transfers ownership
on any bucket, reclaims orphan buckets (on-disk directories without an owner),
and views the global inventory (`GET /admin/buckets`) with orphans and "ghost"
entries.

**Cannot:**
- Disable, delete or make a client of the **last active admin** via the API
  (409): an admin counts only while it is active and its key has not expired.
  Only the local CLI can force it (`--force`).
- Disable, delete or change the role of their own account via the API (409):
  another admin is required.
- Delete the built-in admin or make it a client (409, CLI included): it can
  only be disabled.
- Rename an account. Recreate it instead.

### Owner (`owner`)

On their own bucket an owner reads, writes and syncs data, lists members,
grants and revokes `member` membership for other active accounts, and
transfers ownership to another active account (the ex-owner becomes `member`).

**Cannot:**
- Delete the bucket or reclaim orphans (admin only).
- Grant membership to themselves or to an account that is already owner/member
  (409).
- Grant membership or transfer to a `disabled` account: nothing is created and
  the API answers as for an unknown account (`POST /members` keeps its uniform
  `201`, `POST /owner` answers `404`).
- Revoke the last owner without transferring first (409).

### Member (`member`)

**Can:** read, write and sync bucket data. **Cannot:** list members, change
membership, transfer ownership or delete the bucket (all 403).

### Sharing one bucket between devices

The bucket is the unit of sharing, and an account is a **credential, not a
device**. What must match on every device is the **bucket name** on the same
server:

| Devices | Accounts | Setup |
| --- | --- | --- |
| one person, two computers | the same account | nothing else: the membership belongs to the account |
| one account per device (or two people) | two accounts | `admin client add` each one, then `admin bucket grant` on the bucket |

Prefer one account per device when devices are managed separately:
`admin client rotate-key` and `admin client disable` then act on a single
device. A shared account is one credential everywhere, so revoking it
disconnects every device that holds it.

---

## Hierarchy and Integrity Rules

- **Exactly one owner per bucket.** An account can own and be a member of
  several buckets.
- **Ownership transfer:** the recipient becomes owner even if not a member;
  the ex-owner becomes `member`.
- **Cascade account delete:** with `cascade=true`, deleting an account also
  deletes the buckets it owns and removes its memberships. Without `cascade`,
  deletion is refused (409) if the account owns buckets. If an owned bucket
  cannot be removed, the other buckets are still removed and the account is
  deleted, but the request fails (500) naming the buckets left behind; delete
  them with `admin bucket delete`.
- **Last active admin:** the API refuses (409) any operation that would leave
  no active admin with an unexpired key.
- **Expiry in the future:** an explicit expiry (`expires_at`) must be later than
  now, for the API and the CLI alike.
- **Role change:** the account's WebSocket connections are closed and
  reconnect with the new role.
- **Key rotation:** the new key gets the expiry given with the rotation, or
  none; it never inherits the previous key's expiry.
- **Disabled account:** membership is kept and access returns on re-enable. A
  disabled owner cannot manage the bucket until re-enabled or until an admin
  transfers ownership.

---

## Bucket Property Management

HSYNC has **no per-bucket settings** (unlike S3/MinIO). The settings below are
**global** and apply to all buckets. There are no IAM-style policy documents:
authorization is determined by `(account role, bucket membership)`.

| Aspect | Behaviour |
|---|---|
| Encryption in transit | TLS/WSS required in production (built-in TLS or a reverse proxy). Clients refuse non-encrypted connections to remote servers. |
| Encryption at rest | **Operator responsibility** (e.g. LUKS/disk encryption). |
| Account keys at rest | Stored only as SHA-256 digests of their 256-bit random secret; the plaintext secret exists only when issued. |
| Versioning | **Causal versioning** (vector clocks) resolves sync conflicts. It is not S3-style object versioning: there is no "list versions of a file". |
| Deletions | Tombstones record deletions so they propagate to other clients, and expire after `HSYNC_TOMBSTONE_TTL_DAYS`. |

### Logging

Logs carry per-action labels (see [Log labels](log-labels.md)) and show only
`key_prefix` (first 8 hex chars of the secret) plus account id/name, never the
full token. `last_used_at` records each account's last use (updated at most
every 5 minutes).

### Lifecycle and other global settings

| Setting | Default | Description |
|---|---|---|
| `HSYNC_TOMBSTONE_TTL_DAYS` | 90 (0 = forever) | Days to keep deletion markers before garbage collection. |
| `HSYNC_DELTA_TOKEN_TTL` | 300 s (min 30) | Validity of delta download tokens. |
| `key_expires_at` (per account) | no expiry | Optional expiry of an account's key. |
| `HSYNC_COMPRESSION_ENABLED` | `true` | zstd compression of transfers. |
| `HSYNC_DELTA_ENABLED` | `true` | rsync-style delta transfer endpoints. |
| `HSYNC_MAX_UPLOAD_SIZE` | `10737418240` (10 GiB) | Upload size limit. |
| `HSYNC_CORS_ENABLED` / `HSYNC_CORS_ORIGINS` | `false` / — | CORS control. |
| Rate limits (`HSYNC_RATE_LIMIT_*`) | various | Per-IP limits; admin endpoints use a stricter one (`20/minute`). |

---

## Authentication-Key Management

The token format (`hs_<account_id>_<secret>`) and how it is presented are
described in [Authentication](authentication.md#token-format).

### Key lifecycle

| Operation | Description |
|---|---|
| **Creation** | The token is returned **once** (at account creation or rotation) and cannot be recovered. |
| **Rotation** | Generates a new secret. The old key stops working immediately and WS connections are closed. |
| **Grace period** | With `grace_seconds`, the old key stays valid for a limited window, at most 36500 days (useful for client migration). |
| **Expiry** | `expires_at` (RFC3339) or `valid_days` (at most 36500); `none` removes the expiry. |
| **Revocation** | `disable` blocks authentication (and closes WS) without deleting the account. `enable` restores it. |
| **Deletion** | `delete` removes the account (with `cascade` it also deletes owned buckets). |

### Key scope

Keys have no granular scopes. Scope comes from the **account role**: an `admin`
key has full access (all buckets plus account management); a `client` key
reaches only the buckets it owns or is a member of. To restrict an account to
some buckets, grant membership only on those.

### Built-in admin account

On first start (empty store) the server creates the built-in admin account
(`name=admin`, `role=admin`). Set `HSYNC_ADMIN_KEY` (64 hex) to choose its
secret; otherwise the server generates one and delivers the token **once**.
See [Authentication → Built-in administrator](authentication.md#built-in-administrator).
`HSYNC_ADMIN_KEY` is ignored, with a warning, once accounts exist.

---

## CLI Tools

The CLI operates **directly on the store's filesystem**, so it needs no token.
It is the local administration and recovery tool. All commands live under
`hsync-server admin`.

### Invoke the CLI on your installation

The command must reach the **same data the server uses**, with enough privilege
to read its configuration. On a packaged install the conffile is root-only
(`/etc/hsync-server/hsync-server.conf`, mode `0600`), so the CLI runs as root:
otherwise it reads a different, empty database and reports `(no accounts)` /
`(no buckets)`, and `bucket create` fails on a foreign key.

Replace `…` with the actual subcommand. The examples on this page use the
packaged form, `sudo hsync-server admin …`; for another installation use the row
from this table:

| Installation | Invocation |
| --- | --- |
| Debian package (`.deb`) / RPM package | `sudo hsync-server admin …` (the binary reads `/etc/hsync-server/hsync-server.conf` itself, then works as the service user so the files it creates stay readable by the service) |
| Installer script (Docker Compose) | `cd "$INSTALL_DIR" && docker compose exec server python -m hsync_server admin …` |
| Docker manual / from source (`docker.sh`) | `./docker.sh shell`, then `python -m hsync_server admin …` inside the container |
| From source (`run.sh` / Poetry) | `./run.sh admin …` (or `poetry run hsync-server admin …`) |
| Native systemd (`/opt/hsync`) | as the `hsync` user, source `/opt/hsync/prod.env` and run `/opt/hsync/hsync-server/.venv/bin/hsync-server admin …` |

For native installs, run the CLI from the same directory (or with the same
`HSYNC_STATE_DIR`/`HSYNC_BUCKETS`) as the server being administered. The
commands work while the server runs, except the two deletions described under
[Bucket and membership management](#bucket-and-membership-management-admin-bucket).

### Account management (`admin client`)

```bash
# Create an account (the token is printed once)
sudo hsync-server admin client add --name CLIENT_NAME --role client
sudo hsync-server admin client add --name ops --role admin --valid-days 90

# List accounts (id, name, role, status, generation, prefix, expiry)
sudo hsync-server admin client list

# Rotate a key (the new token is printed once)
sudo hsync-server admin client rotate-key --name CLIENT_NAME
sudo hsync-server admin client rotate-key --id ACCOUNT_ID --grace 3600

# Set/extend/remove expiry
sudo hsync-server admin client set-expiry --name CLIENT_NAME --valid-days 30
sudo hsync-server admin client set-expiry --name CLIENT_NAME --expires-at 2026-12-31T00:00:00Z
sudo hsync-server admin client set-expiry --name CLIENT_NAME --none

# Make an account an admin or a client (--force demotes the last admin)
sudo hsync-server admin client set-role --name CLIENT_NAME --role admin

# Disable / re-enable an account
sudo hsync-server admin client disable --name CLIENT_NAME
sudo hsync-server admin client enable --name CLIENT_NAME

# Delete an account (--cascade deletes owned buckets)
sudo hsync-server admin client remove --name CLIENT_NAME
sudo hsync-server admin client remove --name CLIENT_NAME --cascade

# Force deletion of the last admin other than the built-in one (recovery)
sudo hsync-server admin client remove --name ops --force
```

### Bucket and membership management (`admin bucket`)

```bash
# Create a bucket (the built-in admin becomes its owner)
sudo hsync-server admin bucket create --bucket BUCKET

# Delete a bucket: files, memberships, sync state and preserved versions.
# A ghost (memberships but no directory on disk) is deleted the same way.
sudo hsync-server admin bucket delete --bucket BUCKET

# List all buckets (FS ∪ membership), including orphans and ghosts
sudo hsync-server admin bucket list

# Grant membership (member role only)
sudo hsync-server admin bucket grant --bucket BUCKET --client CLIENT_NAME

# Revoke membership
sudo hsync-server admin bucket revoke --bucket BUCKET --client CLIENT_NAME

# Set/transfer ownership (also reclaims orphans)
sudo hsync-server admin bucket set-owner --bucket BUCKET --client laptop
```

`admin bucket delete` and `admin client remove --cascade` refuse while the
server is serving the same state directory. Delete through the REST API
instead (`DELETE /api/v1/buckets/BUCKET`, or the account delete endpoint with
`cascade=true`), or stop the server first. Every other `admin` command runs
alongside the server.

### Recovery

```bash
# Recover access if the admin token is lost
sudo hsync-server admin client rotate-key --name admin
```

---

## REST API

The complete REST contract is in the [API Reference](api.md). The
administrative endpoints map to the roles above:

| Group | Endpoints | Role required | Details |
| --- | --- | --- | --- |
| Account management | `GET|POST /api/v1/admin/clients`, `rotate-key`, `expiry`, `role`, `disable`, `enable`, `DELETE /clients/{id}` | `admin` | [api.md → Admin](api.md#admin) |
| Bucket inventory | `GET|POST /api/v1/admin/buckets` | `admin` | [api.md → Admin](api.md#admin) |
| Server operations | `GET /api/v1/admin/overview`, `config`, `connections`, `audit`, `activity`; `maintenance/prune-*` | `admin` | [api.md → Operator views and maintenance](api.md#operator-views-and-maintenance) |
| Web console session | `POST|GET|DELETE /api/v1/admin/session` | `admin` | [api.md → Admin console session](api.md#admin-console-session) |
| Bucket ops (create/list/delete) | `/api/v1/buckets…` | creator becomes owner; delete `admin` | [api.md → Buckets](api.md#buckets) |
| Membership & ownership | `GET|POST /api/v1/buckets/{bucket}/members`, `POST …/owner` | `owner`/`admin` | [api.md → Membership and Ownership](api.md#membership-and-ownership) |

Status codes and WebSocket close codes are listed in
[api.md → Error Responses](api.md#error-responses) and
[api.md → WebSocket API](api.md#websocket-api).

---

## Security Guarantees

- **Anti-enumeration:** uniform 404/4009 for "nonexistent" and "inaccessible".
- **Constant-time check:** the secret digest is compared in constant time, and
  each failed verification counts against the client network's
  `HSYNC_RATE_LIMIT_AUTH` budget.
- **No secrets in logs:** only `key_prefix` plus id/name.
- **Immediate revocation:** rotate/disable through the API close the account's
  WS at once; a change made with the admin CLI takes effect at the next
  frame, ping or broadcast.
- **Last admin protected:** the API cannot leave zero active admins.
- **Token not recoverable:** shown once, only its SHA-256 digest is stored (the
  generated built-in admin token is written once to a `0600` file when there is
  no terminal).

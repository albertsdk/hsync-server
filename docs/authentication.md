# Authentication — Server Mode (Server-Side)

This document describes how the **HSYNC Server** authenticates clients in
**Server Mode** using per-account tokens. For the shared contracts (CID format,
message schema, protocol versioning), see
[`hsync-common/docs/authentication.md`](https://github.com/albertsdk/hsync-common/blob/main/docs/authentication.md).

## Overview

The server authenticates each client with a **per-account token** of the form
`hs_<account_id>_<secret>`. Each account has a role (`admin` or `client`) and
bucket memberships. The admin role can manage accounts and access all buckets;
a client role accesses only buckets it owns or is a member of.

## Token format

```text
hs_<account_id 21 alnum>_<secret 64 hex>
```

The token is presented as `Authorization: Bearer <token>` (REST) and as the
`token` field of the WS `auth` frame. Clients treat the token as an opaque
string — no parsing is required on the client side.

## Built-in administrator

On first start (empty account store) the built-in admin account is created:

- If `HSYNC_ADMIN_KEY` (64 lowercase hex) is set in the environment: used
  silently as the admin secret. Ideal for CI/deploy automation.
- If absent: a secret is generated and the full token `hs_<id>_<secret>` is
  delivered once. On an interactive terminal it is printed to stderr; when
  stderr is not a TTY (systemd/journald, container log drivers) it is written to
  `<state_dir>/builtin_admin_token` with mode `0600`, so it never reaches a
  captured log stream. **It is not recoverable**: move it to your secret store
  and delete the file.

That account has `name=admin`, `id=HsyncAdminBuiltinId01`, `role=admin`.

## Authentication flow (WebSocket)

```text
Client                              HSYNC Server
  │                                       │
  │── WSS connect ───────────────────────▶│
  │     /api/v1/buckets/{bucket}/events/{cid} │
  │                                       │
  │── {"type": "auth",                    │
  │    "token": "hs_<id>_<secret>",       │
  │    "app_version": "1.2.3",            │
  │    "protocol_version": "ws/1",        │
  │    "capabilities": ["compression",    │
  │                     "delta"]} ───────▶│
  │                                       │── validate protocol_version
  │                                       │── validate CID format
  │                                       │── verify account token (SHA-256)
  │                                       │── check bucket access (membership)
  │                                       │   ├── ❌ no access → close 4009
  │                                       │   └── ✅ → register connection
  │                                       │
  │◀── {"type": "auth", "status": "ok"} ──│
  │                                       │
  │◀── {"name": "added", ...} ────────────│  (file change events)
```

## Authorization

| Action | Admin | Owner | Member | Others |
|---|---|---|---|---|
| Read/sync bucket data | ✅ all | ✅ own | ✅ member | 404 / WS 4009 |
| Create bucket | ✅ | ✅ (becomes owner) | ✅ (becomes owner) | ✅ |
| Delete bucket | ✅ | 403 | 403 | 404 |
| Grant/revoke membership | ✅ any | ✅ own | 403 | 404 |
| Transfer ownership | ✅ any | ✅ own | 403 | 404 |
| Manage accounts | ✅ | 403 | 403 | 403 |

Non-members and non-existent buckets return the same 404 (REST) or 4009 (WS) —
no existence leak.

## Key points

1. **WSS only**: the transport is encrypted end-to-end.
2. **CID in the URL path**: the session CID is part of the WebSocket URL. The
   account id is inside the token — they are distinct identities.
3. **Account token as bearer**: the `token` field carries the account token.
   Invalid, disabled, or expired tokens close with 4003.
4. **Bucket access check**: after auth, the server checks that the account has
   access to the requested bucket. Failure closes with 4009 (indistinguishable
   from "bucket not found").
5. **Connection slot after auth**: the per-IP/global WebSocket slot is reserved
   only once the token is accepted, so unauthenticated sockets cannot exhaust the
   allowance of the addresses behind a proxy.
6. **CID ownership**: a CID already owned by another account is refused with
   4000, so a member cannot evict another account's session by reusing its CID.
   The same account may always reclaim its own CID.
7. **Grace window**: a session opened with the *previous* key (rotation grace)
   is closed as soon as that window lapses, not only at the next rotation.
8. **Revocation**: rotate-key (immediate) and disable through the API close the
   account's WS connections at once; the same change made with the admin CLI
   (a separate process) takes effect at the next frame, ping or broadcast, which
   re-check the key.
9. **CLI recovery**: `sudo hsync-server admin client rotate-key --name admin` on
   the server host (the packaged CLI runs as root, so it reads the root-only
   conffile and the service's database) recovers access without a token.

Rotating a key that has already expired grants no grace window: the expired
credential stays revoked.

## Source code

| Component | File |
|---|---|
| Account store (tables, secret hashing, admin bootstrap, CRUD) | `hsync_server/auth_store/` |
| Token verification + AuthContext + dependencies | `hsync_server/auth.py` |
| Bucket endpoints (ownership, authz) | `hsync_server/api/buckets.py` |
| Membership/owner API | `hsync_server/api/members.py` |
| Admin REST API | `hsync_server/api/admin.py` |
| WebSocket auth + re-checks | `hsync_server/api/events.py` |
| Connection manager (account binding) | `hsync_server/api/connection_manager.py` |
| CLI admin commands | `hsync_server/cli/` |

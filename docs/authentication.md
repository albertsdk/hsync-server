# Authentication — Server Mode (Server-Side)

How the **HSYNC Server** authenticates clients in **Server Mode**. For the
shared contracts (CID format, message schema, protocol versioning), see
[`hsync-common/docs/authentication.md`](https://github.com/albertsdk/hsync-common/blob/main/docs/authentication.md).

## Overview

Each client authenticates with a **per-account token** (API key). Each account
has a role (`admin` or `client`) and bucket memberships. An admin manages
accounts and accesses all buckets; a client accesses only the buckets it owns
or is a member of.

## Token format

```text
hs_<account_id 21 alnum>_<secret 64 hex>
```

Send the token as `Authorization: Bearer <token>` (REST) or in the `token`
field of the WebSocket `auth` frame.

## Built-in administrator

On first start (empty account store) the built-in admin account is created:

- If `HSYNC_ADMIN_KEY` (64 lowercase hex) is set, it is used as the admin
  secret. Ideal for CI and deploy automation.
- Otherwise a secret is generated and the full token is shown once. On an
  interactive terminal it is printed to stderr; when stderr is not a TTY
  (systemd/journald, container log drivers) it is written to
  `<state_dir>/builtin_admin_token` with mode `0600`, so it never reaches a log
  stream. **It is not recoverable**: move it to your secret store and delete
  the file.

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
  │    "label": "Office NAS",             │
  │    "app_version": "1.2.3",            │
  │    "protocol_version": "ws/1",        │
  │    "capabilities": ["compression",    │
  │                     "delta"]} ───────▶│
  │                                       │── verify account token
  │                                       │── check protocol_version, label
  │                                       │── check bucket access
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
| Delete bucket | ✅ | 403 | 403 | 403 |
| Grant/revoke membership | ✅ any | ✅ own | 403 | 404 |
| Transfer ownership | ✅ any | ✅ own | 403 | 404 |
| Manage accounts | ✅ | 403 | 403 | 403 |

Non-members and non-existent buckets get the same 404 (REST) or 4009 (WS),
except on delete, where every non-admin gets 403.

## Key points

1. **Encrypted transport**: use WSS/HTTPS. The server refuses plaintext on a
   non-loopback address unless TLS is enabled or `HSYNC_ALLOW_PLAINTEXT=true`
   (TLS-terminating proxy).
2. **CID and account id**: the session CID is part of the WebSocket URL; the
   account id is inside the token. They are distinct identities.
3. **Token errors**: an invalid, disabled or expired token closes with 4003.
4. **Bucket access**: no access closes with 4009, indistinguishable from
   "bucket not found".
5. **CID ownership**: a CID already owned by another account is refused with
   4000, so a member cannot evict another account's session. The same account
   may always reclaim its own CID.
6. **Revocation**: rotating a key or disabling an account through the API
   closes its WebSocket connections at once; the same change made with the
   admin CLI takes effect at the next frame, ping or broadcast. A session
   opened with the *previous* key during the rotation grace window is closed
   when the window lapses. Changing an account's role closes its connections
   too (at once through the API, at the next frame, ping or broadcast with the
   CLI); the client reconnects with the new role.
7. **CLI recovery**: `sudo hsync-server admin client rotate-key --name admin`
   on the server host recovers access without a token.

Rotating a key that has already expired grants no grace window.

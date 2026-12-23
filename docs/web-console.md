# Web Admin Console

Administer the server from a browser: accounts and their keys, buckets, owners
and members, with a dashboard of what needs attention. The console is part of
the server and is on by default; it uses the same admin API as the CLI.

## Open the console

The console lives under `/admin/` on the server's own address. It answers only
from the networks in `HSYNC_ADMIN_ALLOWED_NETWORKS`, or from the server itself
when that list is empty: elsewhere it returns `403`.

On the server itself, open:

```text
https://localhost:9753/admin/
```

From another machine, either list its network in `HSYNC_ADMIN_ALLOWED_NETWORKS`
([Security Best Practices](security-best-practices.md#keep-the-web-admin-console-on-your-admin-networks)),
or forward the port over SSH and open the same `localhost` address on your
machine:

```bash
ssh -L 9753:127.0.0.1:9753 user@server
```

The session cookie is `Secure`, so the browser keeps it only over HTTPS or on
`http://localhost`. On a cleartext server, use the SSH tunnel.

## Sign in

Paste the token of an **admin** account (`hs_<id>_<secret>`) and choose
**Sign in**. The token is sent once and is not stored in the browser: the server
answers with a session cookie that JavaScript cannot read.

- A session ends after 30 minutes without activity and 12 hours after sign-in,
  or when you choose **Log out**. Restarting the server ends every session.
- Disabling or deleting the account, rotating its key, or removing its admin
  role ends its sessions at the next request.
- Only the account's current key signs in: during a rotation grace window the
  previous key still works for clients, not for the console.
- Sign-in attempts share the admin rate limit; past it the form answers
  "Too many attempts".

## What you can do

| Page | Tasks |
| --- | --- |
| **Dashboard** | Version, uptime, TLS certificate, free disk space against the reserve, account and bucket counts, live connections. Alerts for TLS off, a certificate expiring within 30 days, low disk space, keys expiring within 14 days, and buckets without an owner. |
| **Accounts** | Create an account (its token is shown once), rotate a key, set or remove its expiry, disable, enable or delete an account. |
| **Buckets** | Create a bucket for an owner; open a bucket to change its owner, grant or revoke members, or delete it with its history. |

The account you are signed in with cannot rotate its own key, be disabled or be
deleted from the console, since each would end the session: use another admin
account or the CLI.

Destructive actions ask for confirmation, and deleting a bucket or an account
asks you to type its name. Every change made through the console is recorded in
the server's admin audit trail, attributed to your account
([API Reference → Operator views](api.md#operator-views-and-maintenance)).

The theme (system, light, dark) and the language (English, Italian) are under
the sidebar and are kept in the browser.

## Turn it off

Set `HSYNC_WEBUI_ENABLED=false` and restart: `/admin/` and the console session
endpoints are no longer served. The CLI and the admin API keep working.

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| `403` on `/admin/` | Your address is outside `HSYNC_ADMIN_ALLOWED_NETWORKS` (or not loopback when the list is empty). In a container, the browser arrives from the bridge network. |
| `404` on `/admin/`, and the log says the build has no console assets | The server was built without the console; see [From source → Build the web console](getting-started-source.md#build-the-web-console). |
| Sign-in succeeds, then you are back at the sign-in form | The browser dropped the `Secure` cookie: use HTTPS or an SSH tunnel to `localhost`. |
| "This token cannot open the console" | The token belongs to a client account, or it is a rotated-out key. |

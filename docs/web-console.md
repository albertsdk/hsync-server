# Web Admin Console

Administer the server from a browser: accounts and their keys, buckets and
their members, version history, live connections, maintenance and the audit
log, with a dashboard of what needs attention. The console is part of
the server and is on by default; it uses the same admin API as the CLI.

<img src="assets/screens/01-console-dashboard.png" alt="Console dashboard: an alert for a key about to expire, counters for accounts, buckets, connections and free disk, charts of the last hour, the TLS certificate and the Updates panel" width="800">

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
**Sign in**. After a package or script install, the value of `HSYNC_ADMIN_KEY`
works too: the form completes it into the built-in admin's token,
`hs_HsyncAdminBuiltinId01_<HSYNC_ADMIN_KEY>`. The token is sent once and is not stored in the browser: the server
answers with a session cookie that JavaScript cannot read.

- A session ends after 30 minutes without activity and 12 hours after sign-in,
  or when you choose **Log out**. Activity means using the console in any of
  its tabs: the refreshes a page makes on its own do not keep an unattended
  screen signed in. Restarting the server ends every session.
- Disabling or deleting the account, rotating its key, making it a client, or
  letting its key expire ends its sessions at the next request.
- Only the account's current key signs in: during a rotation grace window the
  previous key still works for clients, not for the console.
- Sign-in attempts share the admin rate limit; past it the form answers
  "Too many attempts".

## What you can do

| Page | Tasks |
| --- | --- |
| **Dashboard** | Version, uptime, TLS certificate, free disk space against the reserve, account and bucket counts, live connections; charts of the last hour (connections, sync requests and server errors per minute, free disk), with a table view. Alerts for TLS off, a certificate expiring within 30 days, low disk space, keys expiring within 14 days, active accounts whose key has expired, buckets missing on disk or without an owner, settings waiting for a restart, and a newer hsync-server release. "Nothing needs your attention" appears only once every check could run; a check that fails is reported instead. The **Updates** panel shows the newest release the server found, when it last looked and a link to the release notes; **Check now** asks GitHub at once; see [Release check](#release-check). |
| **Accounts** | Create an account (its token is shown once), rotate a key, set or remove its expiry, change its role, disable, enable or delete an account. |
| **Buckets** | Create a bucket for an owner; open a bucket to change its owner, grant or revoke members, browse and restore its preserved versions (filtered by path, a page at a time), or delete the bucket with its history. |
| **Connections** | The clients connected right now, by account, device (name and ID), bucket and address; disconnect one (it reconnects on its own: disable the account to keep it out). |
| **Maintenance** | Delete old conflict copies and leftover overwrite backups, and prune preserved versions past an age or a size budget. Each action previews what it would delete first. |
| **Audit log** | Every change made through the admin API, by whom, from where and with what result, with what the request asked (a preview or a deletion, the settings changed, the target account), never a secret. |
| **Settings** | Every server setting, one section per page (network, security, TLS, storage, transfers, rate limits, WebSocket, logging, development; also reachable from the search, Ctrl K). Each setting shows a label and help in your language, with its `HSYNC_*` variable underneath. The filter and "only changed" search every section. Change the editable settings and save them together; see [Change settings](#change-settings). The TLS section also shows the certificate clients pin (fingerprint and expiry). Secrets are never shown. |

### Find your way

To jump anywhere, press **Ctrl+K** (**⌘K** on a Mac) or click **Search** at the
top of the sidebar, then type part of a page, account or bucket name: arrows
move through the results, Enter opens one, Escape closes the search. An account
opens the account list filtered to its name, a bucket opens its detail page.

The theme (system, light, dark) and the language are under the sidebar and are
kept in the browser. The console speaks the languages of the whole platform:
Chinese (Simplified), Dutch, English, French, German, Italian, Japanese, Polish,
Portuguese (Brazil), Russian and Spanish; on the first visit it follows the
browser's language, or English.

Destructive actions ask for confirmation, and deleting a bucket or an account
asks you to type its name. Every change made through the console is recorded in
the server's admin audit trail, attributed to your account
([API Reference → Operator views](api.md#operator-views-and-maintenance)).

Refusals appear in your language; one the console has no text for shows the
server's English message.

### Accounts and keys

<img src="assets/screens/02-console-accounts.png" alt="Accounts page: name, role, status, key prefix, expiry and last use of each account, with buttons to rotate the key, change the role, set the expiry, disable and delete" width="800">

The account you are signed in with cannot rotate its own key, change its role,
be disabled or be deleted from the console, since each would end the session:
use another admin account or the CLI. The built-in admin can be disabled, not
deleted or made a client. Rotating the built-in admin's key retires
`HSYNC_ADMIN_KEY`: from then on, sign in with the new token, which the dialog
shows once. A change that would leave no active admin with a valid key is
refused.

A key expiry is **never**, **after a number of days** (at most 36500), or **on a date**: the
key stops working at the end of that day, in the browser's timezone, and the
day must be after today. A key whose expiry lies ahead also offers **keep the
current expiry**, which keeps it to the second. Rotating a key gives the new
key the expiry you choose in the dialog, which starts from keeping the current
one; when the current key has already expired, the dialog asks you to choose,
so a rotation never lifts an expiry unless you pick **never**.

### Buckets and preserved versions

<img src="assets/screens/03-console-bucket.png" alt="Page of the documents bucket: its owner and members, and the version history with a Restore button for each overwritten or deleted file" width="800">

Restoring a version puts it back at its path as a new change that clients sync;
if a file is there now, the restore is refused unless you choose to replace it,
and the replaced content is preserved first. For a version that was overwritten,
replacing is preselected, since its path holds the newer file; after a refusal
because the path is taken, it is selected for the next attempt.

A bucket **missing on disk** (its directory is gone but the server still holds
its memberships or versions) can only be deleted: its members and preserved
versions are listed, but a version cannot be restored without the directory.
Deleting any bucket removes its files, memberships, sync state and preserved
versions.

### Maintenance

<img src="assets/screens/04-console-maintenance.png" alt="Maintenance page: the preview of the conflict copies older than 30 days lists two files, above the button that deletes them" width="800">

A maintenance preview belongs to the criteria it ran with: changing the age, the
size budget or the bucket discards it, so a deletion always runs with the
criteria you saw. It selects again when it runs: an item that has aged past the
limit since the preview is deleted too, and the result reports the final count.

The console does not rotate the TLS certificate: use
`hsync-server admin tls rotate`.

## Change settings

<img src="assets/screens/05-console-settings.png" alt="Settings page, Logging section: a setting set in the environment, one with an unsaved change, one that only the environment can change, and the bar with Discard and Save changes" width="800">

Edit a setting, then choose **Save changes** in the bar that appears: all the
edits are saved together, or none if one is not valid (its message appears next
to it). A size left empty is not valid: enter `0` where it means no limit.
**Discard** drops the unsaved edits; **Restore default** drops a change
saved from the console. Unsaved edits survive moving to another page of the
console or another settings section, not signing out or closing the tab; a dot
next to a section marks its unsaved edits. While edits are unsaved, the browser
asks before leaving or reloading the console, from whichever page.

| Badge | Meaning |
| --- | --- |
| **Unsaved** | Edited here and not saved yet; **Undo** drops the edit. |
| **Changed** | Saved from the console. |
| **Set in the environment** (variable icon) | Where the value comes from: the environment, the env-file or a command-line option (such as `--ssl` or `--log-level`) sets it, and wins over the console. Change it there and restart the server. |
| **Environment only** (lock icon) | What the setting is: critical (admin key and networks, the admin and failed-sign-in rate limits, trusted proxies, bind address and port, cleartext, paths, TLS, the console itself, log file), so the console never changes it. Change it in the env-file and restart. A critical setting the environment sets shows both badges. |
| **Applies at restart** | Saved at once, in effect from the next start. |
| **Restart pending** | Saved, but the server still runs with the value shown next to it. A banner lists these settings until you restart the server. |

The other settings apply at once. The console never restarts the server: for a
package install, `sudo systemctl restart hsync-server`.

The changes are stored in `<state_dir>/settings.json`
(`/var/lib/hsync-server/state/settings.json` for a package install), readable by
the server's user only. Delete the file and restart to return every setting to
the env-file and the defaults.

## Release check

The **Updates** panel on the dashboard tells you whether a newer hsync-server
release is published. The server reads the newest stable release from
`https://github.com/albertsdk/hsync-server/releases/latest` (prereleases are
never offered) and compares it with the version it runs.

- **Check now** asks GitHub at once, whatever the setting below; the audit log
  records each such check.
- **Check for new releases** (`HSYNC_UPDATE_CHECK`, Settings → Network, applies
  at once) makes the server check by itself: at startup, then every 24 hours.
  It is off by default, because each check shows the server's address to
  github.com. A check from the button counts as the daily one.
- A newer release also appears among the dashboard alerts and in the server log.
- When GitHub cannot be reached (no Internet access, a proxy that refuses it)
  the panel says so and keeps the release found before, if any. The server
  honours the usual `HTTPS_PROXY` and `NO_PROXY` variables.

The server never downloads or installs anything: upgrade it the way you
installed it (pull the new image, `apt` or `dnf`, `install.sh`, `pipx`); see
[Operations → Upgrade Guide](operations.md#upgrade-guide).

## Turn it off

Set `HSYNC_WEBUI_ENABLED=false` and restart: `/admin/` and the console session
endpoints are no longer served. The CLI and the admin API keep working.

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| `403` on `/admin/`, with a page naming your address | Your address is outside `HSYNC_ADMIN_ALLOWED_NETWORKS` (or not loopback when the list is empty, as after a fresh install). List its network, or use the SSH tunnel above. In a container, the browser arrives from the Docker network's gateway: see [Docker → Open the web admin console](getting-started-docker.md#open-the-web-admin-console). |
| `404` on `/admin/`, and the log says the build has no console assets | A source checkout where the console was never built: see [From source → Build the web console](getting-started-source.md#build-the-web-console). Packages, images and binaries always include it. |
| The sign-in form warns that the page is not served over HTTPS | The browser would drop the `Secure` session cookie: use HTTPS, or an SSH tunnel to `localhost`. |
| "This token is not valid" with the key from the conffile | The key was copied incompletely or with other characters: it is exactly 64 lowercase hex characters. `sudo grep '^HSYNC_ADMIN_KEY=' /etc/hsync-server/hsync-server.conf` shows it. |
| "This token cannot open the console" | The token belongs to a client account, or it is a rotated-out key. |
| "Too many requests from this address" | The admin rate limit (`HSYNC_RATE_LIMIT_ADMIN`, 20 requests per minute to each admin endpoint per client address) is spent. Several console tabs, or several operators behind one address, share it. Wait a minute; the limit is set only in the environment. |

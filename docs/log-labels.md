# Log Labels

`hsync-server` emits bracketed action labels at the start of log lines
(e.g. `[UPLOAD]`, `[WS]`) to tag REST and WebSocket operations. This page lists
every label that can appear in the server logs.

> The complete, cross-project catalog (descriptions, color categories, and which
> project emits each label) lives in
> [`hsync-common/docs/log-labels.md`](https://github.com/albertsdk/hsync-common/blob/main/docs/log-labels.md).
> This page lists only the labels this server emits.

Labels are colored by **semantic category** (transfer=cyan, upload/create=green,
modify/rename=blue, delete=red, security=red, infrastructure=magenta). Color is
applied according to `--color` (`auto` on a TTY, `always`, `never`) and honors
`NO_COLOR` in `auto` mode.

## REST file operations

Emitted when a file endpoint succeeds.

| Label | Category | Meaning |
|-------|----------|---------|
| `[UPLOAD]` | upload | A file was uploaded (`POST /api/v1/buckets/{bucket}/files`) |
| `[DOWNLOAD]` | transfer | A file was downloaded (`GET .../files/download`), with size and optional `zstd` |
| `[DELETE]` | delete | A file (and its backup, if any) was deleted (`DELETE .../files`) |
| `[RENAME]` | rename | A file or directory was moved (`PATCH .../files`) |
| `[SYMLINK]` | create | A symbolic link was created (`POST .../symlinks`) |
| `[PERMISSION]` | permission | A file's permissions or mtime were updated (`PATCH .../files/permissions`) |

## WebSocket event relay

Emitted when the server relays a client's event to the other clients in the
bucket.

| Label | Category | Meaning |
|-------|----------|---------|
| `[CREATE]` | create | Relayed a directory/file creation event |
| `[MODIFY]` | modify | Relayed a file modification event |
| `[RENAME]` | rename | Relayed a rename/move event |
| `[DELETE]` | delete | Relayed a deletion event from a peer |
| `[SYMLINK]` | create | Relayed a symbolic-link creation event |

## Security

| Label | Category | Meaning |
|-------|----------|---------|
| `[SECURITY]` | security | Rejected an unsafe inbound path or link (traversal, absolute, internal name, link target outside the bucket) on a relayed event, a move, a symlink upload or a history restore |

## Infrastructure

| Label | Category | Meaning |
|-------|----------|---------|
| `[WS]` | infrastructure | WebSocket transport message (e.g. dropping a dead connection) |

## Related

- [REST API](api.md)
- [Operations](operations.md)
- [Canonical label catalog](https://github.com/albertsdk/hsync-common/blob/main/docs/log-labels.md)

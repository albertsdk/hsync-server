# HSYNC Server — WebSocket (`api/events.py` + `api/events_handlers/`)

Real-time event fan-out. One WS endpoint; events received from a client are
applied to disk and rebroadcast to the other subscribers of the same bucket.

## Map

| Component | Entry points | Role |
| --- | --- | --- |
| Endpoint | `hsync_server/api/events.py::ws_events` | `WS /api/v1/buckets/{bucket}/events/{cid}` on `public_router`; header auth is impossible for WS, so auth is the first frame |
| Handshake | `hsync_server/api/events.py::_dispatching_authenticate` | shared `hsync_common.protocol.handshake` (auth frame, `build_ws_auth_ok`/`build_ws_auth_error`, `decode_capabilities`) |
| Registry | `hsync_server/api/connection_manager.py::ConnectionManager`, `hsync_server/api/connection_manager.py::BucketConnectionManager`, `hsync_server/api/connection_manager.py::bucket_manager` | per-bucket pools, global slot accounting, presence, broadcast; singleton shared with REST |
| Handlers | `hsync_server/api/events_handlers/handlers.py::handle_added_event`, `::handle_modified_event`, `::handle_deleted_event`, `::handle_renamed_event`, `::handle_symlink_event` | one per `EventName` (`hsync-common/hsync_common/models/event.py::EventName`): mutate disk, keep hash cache/tombstones consistent, then rebroadcast |
| Validation | `hsync_server/api/events_handlers/validation.py::is_path_within_bucket`, `hsync_server/api/events.py::_event_paths_safe` | containment and wire-path gates |
| Presence | `hsync_server/api/events.py::_broadcast_presence`, `hsync_server/api/connection_manager.py::BucketConnectionManager.presence_counts` | `presence` frame on every join/leave; same pair as `GET …/presence` |

## Invariants & gotchas

**Handshake and admission**
- Token verify (`hsync_server/auth.py::verify_token`) runs on a worker thread so the account-store read never blocks the loop; a `protocol_version` mismatch against `PROTOCOL_VERSION_WS` is a hard fail.
- The auth frame's `label` (device name, `hsync-common/hsync_common/device_name.py::is_valid_device_name`) is checked last, so an unauthenticated peer learns nothing from it; a refused one answers `invalid_label`, closes `4000` and is never logged. It lives on `hsync_server/api/connection_manager.py::ConnectionEntry` for log lines (`::describe_client`) and the admin list only: it is not unique, never keys a lookup and is not sent to other clients.
- Bucket missing and no membership both close `4009` (indistinguishable). An admin token from outside the admin networks closes `4003`; a cid owned by another account closes `4000`.
- The reply advertises the server's **honest** capability set (ADR-0024): `tombstones` + `vector_clocks` always, `compression`/`delta` only when enabled.
- Transfer-session frames (ADR-0071) go only to connections that advertise `early_download` and never to the sender: `hsync_server/api/connection_manager.py::ConnectionManager.send_stream_frame`; `hsync_server/api/events.py::_announce_open_sessions` covers a device that connects later.
- The token is verified **before** the per-IP slot is reserved (`hsync_server/api/connection_manager.py::BucketConnectionManager.try_acquire_slot`), so unauthenticated sockets cannot exhaust the allowance of the addresses behind a proxy. Handshakes still authenticating hold a slot from a separate pool (`::try_acquire_handshake`), released in `finally`; past it the socket closes `1013`.
- Admission refusals during auth (`AuthRateLimitedError`: the failed-verification budget) close `1013`. Slot and budget keys are `source_budget_key` values (IPv6 `/64`).
- Auth must arrive within `get_ws_auth_timeout`, else the connection is dropped.
- Frame size is capped by uvicorn's `ws_max_size` (`hsync_server/__main__.py::main`), so an oversized frame is refused before it is buffered.

**Per-message rules**
- `hsync_server/api/events.py::_process_one_message` consumes the `TokenBucket` **before** `json.loads` and never logs the frame body: a malformed frame costs no unbounded parse or log volume. Over budget the frame waits and nothing else is read meanwhile: the sender is throttled and no event is lost.
- Every frame, ping and broadcast re-checks `hsync_server/auth.py::session_is_live`, which adds the rotation-grace deadline and the admitted role to the account check; a session accepted with the prior key ends when its window lapses, and one whose account changed role ends (the admin API closes it at once).
- Wire-path gate: every `src`/`dst` `filepath`/`path` goes through `validate_remote_relpath` before dispatch; when a payload carries several keys, *all* must validate (no smuggling via a second key). The `cid` (`is_valid_cid`) and the `{bucket}` segment (`is_valid_bucket`; `%2e%2e` would escape the storage root) are validated at accept time.
- Symlink targets use the shared `is_safe_symlink_target`, including late-binding parent refs (`hsync-common/hsync_common/path_validation.py::has_late_binding_parent_ref`); `renamed` refuses a move that would carry a relative link outside the bucket (`::links_stay_confined`), logged `[SECURITY]`.

**Registry**
- A reconnecting cid evicts the stale registration **only for the same account** (`hsync_server/api/events.py::_register_client`); otherwise a member could evict someone else's session by reusing its CID. `hsync_server/api/authz.py::check_session_cid` applies the same rule to every REST change (`409`): `send_message` skips `event.cid`, so a borrowed CID would hide the change from its owner.
- `disconnect(cid, websocket)` drops the entry only if it still belongs to the closing socket. Broadcast re-checks each recipient's authz, iterates a snapshot and evicts dead sockets per connection (`hsync_server/api/connection_manager.py::ConnectionManager._send_to_all`); `send_message` skips the originating cid.
- The registry and presence counters are in-process: correct only because of the one-process-per-state-directory lock (see [../decisions.md](../decisions.md)).

**Event semantics**
- `renamed` carries causal version entries across the rename (`hsync_server/versions.py::move_version` / `::move_version_prefix`), records a deletion marker for each vacated path, makes the moved version dominate the marker it replaces (`hsync_server/tombstones.py::supersede_deletion`: with its old clock, a device coming back with that marker would delete the file everywhere), and treats this bookkeeping as best-effort so it never aborts the broadcast. It is **idempotent for a moved subtree**: a descendant whose source is gone while its destination exists is an already-applied rename (skipped, no rebroadcast); a missing source *without* a destination still raises. A file rename whose destination exists is refused, as in `PATCH …/files`: the client sends an overwriting move as a delete plus an upload. The `RENAME` log line comes only after the on-disk rename succeeded.
- `deleted` preserves the content in history, then records a causal tombstone (`hsync_server/maintenance.py::delete_path_state`); a later upload clears it. A file deletion names the version it removed (content hash and clock): when the bucket holds different content that clock does not cover, the newer upload wins and nothing is broadcast (`hsync_server/api/events_handlers/handlers.py::_deletes_unseen_version`).
- A directory deletion must list what the sender knew (`Dir.files`, possibly empty) and is refused without it. `hsync_server/api/events_handlers/tree_delete.py::remove_tree` applies the file rule entry by entry: unlisted or newer files stay with their parent directories, the broadcast names only what is gone, and what stays is re-announced as `added` under the server cid so that the sender receives it too.
- **Tree delete is authoritative for its subtree.** The in-flight window (`hsync-common/hsync_common/deletions.py::begin_tree_delete`, closed in `finally`) is opened **before** the offloaded call; every writer checks the same registry: REST endpoints raise `ConflictError` (409), WS `added`/`modified` are dropped (`hsync_server/api/events_handlers/handlers.py::_drop_inside_tree_delete`). Offloading alone is not enough — a streaming upload on another thread writes regardless; without the window `rmtree` fails with `ENOTEMPTY`, nothing is broadcast and the folder returns on the next reconcile. Removal is entry by entry, then `rmdir` of what emptied.
- `deleted` on a **symlink path** unlinks the entry itself (dangling included), in both the `filepath` and the directory (`path`) shape: the producer cannot tell them apart (the watcher reports a removed link as a directory event), so the tolerance lives in `hsync_server/api/events_handlers/handlers.py::_remove_entry`. Same rule as REST delete, see [rest-api.md](rest-api.md).

## Cross-repo contracts

- WS schema: `hsync-common/hsync_common/protocol/ws/ws-schema.json`; handshake constants in `hsync_common.protocol.handshake`. Clients: `hsync-client/hsync_client/remote/websocket.py`, Android mirrors.

## See also

[rest-api.md](rest-api.md), [infrastructure.md](infrastructure.md), `../docs/internal/architecture.md` (WS sequence diagram).

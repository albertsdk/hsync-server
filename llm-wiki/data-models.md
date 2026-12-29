# HSYNC Server — Data & state

The server owns **no** sync data types: models come from `hsync_common.models`
(`hsync-common/llm-wiki/data-models.md`). It adds process-local caches, the
SQLite stores and the history store.

## Map

| State | Owner | Lifetime / persistence |
| --- | --- | --- |
| SHA-256 cache | `hsync_server/hashes.py::FILE_HASHES` | memory, bounded LRU, rebuilt at startup; installed as hsync-common's `File.get` provider (see [modules/infrastructure.md](modules/infrastructure.md)) |
| Delta signature cache | `hsync_server/api/files/delta/signatures.py::_signature_cache` | memory, lock-guarded, recomputed on demand |
| Delta literal tokens | `hsync_server/api/files/delta/tokens.py::delta_token_store` | memory + payload temp files, TTL-reaped |
| WS pools | `hsync_server/api/connection_manager.py::bucket_manager` | memory (live connections) |
| Tombstones (per bucket) | `hsync_server/tombstones.py::get_tombstone_store` | cached + `tombstones` table of `server/<bucket>.db` |
| Versions (per bucket) | `hsync_server/versions.py::server_version_info` | cached + `versions` table of `server/<bucket>.db` |
| Accounts + membership | `hsync_server/auth_store/store.py::AuthStore` | global `server/_auth.db` (`clients`, `bucket_members`) |
| Audit trail | `hsync_server/auth_store/audit.py::AuditMixin` | `admin_audit` table of `server/_auth.db`, bounded to `AUDIT_MAX_ROWS` |
| Console sessions | `hsync_server/admin_sessions.py::admin_sessions` | memory only, SHA-256 of the id; lost on restart (ADR-0067) |
| Served certificate, start time | `hsync_server/server_info.py` | memory, recorded at bind/startup for the admin overview |
| History | `hsync_server/history.py` | files under `<state dir>/history`, outside every served bucket |

## On-disk layout

```
<buckets_path>/<bucket>/...          real files; .hsynckeep keeps empty dirs alive
<state_dir>/server/<bucket>.db       versions + tombstones (ADR-0025)
<state_dir>/server/_auth.db          accounts + membership + admin audit trail
<state_dir>/server/.server.lock      single-process instance lock
<state_dir>/.hsyncnodeid             reserved server node cid
<state_dir>/history/<bucket>/<id>/   preserved bytes (ADR-0057)
<name>.hsync-part                      in-progress resumable upload
<bucket>/.hsync-stream-<random>.hsync-part staging of an open transfer session (ADR-0070) or a running upload
```

No `.hsyncfolder` marker is written into served buckets; the `buckets` table maps
name → folder UUID. Sentinel helpers: `hsync_server/api/file_utils.py::ensure_sentinel_in_dir`,
`hsync_server/api/file_utils.py::cleanup_empty_dir`.

## Invariants & gotchas

**Hash cache**
- `sha256(path) -> (digest, *content_identity)`; a digest is served only while the file's current identity (`hsync-common/hsync_common/fs_identity.py::content_identity`) matches, else the entry is dropped and callers recompute.

**Accounts and membership (`hsync_server/auth_store/`)**
- Server-only tables, not part of the common `sqlstore` schema. `clients.name` is unique and immutable; a partial UNIQUE index enforces exactly one owner per bucket. Deleting a bucket removes its rows here and its state from the per-bucket DB (`hsync_server/bucket_state.py::purge_bucket_state`).
- `AuthContext` (`hsync_server/auth.py::AuthContext`) is the frozen identity on `request.state.auth` and in the WS loop; it carries `key_kind`/`prior_expires_at` because a long-lived session must re-check the rotation grace deadline itself (`hsync_server/auth.py::session_is_live`).
- A disabled grant target is refused without a membership and without a distinct answer (`grant_member` returns `False`) — the endpoint stays uniform.
- `AuthStore` is the single source of truth for account CRUD, membership, transfer/reclaim, cascade delete and the last-admin invariant. Explicit transactions use `hsync-common/hsync_common/models/sqlstore.py::sqlite_transaction` (`BEGIN IMMEDIATE`, rollback on any exception): the store shares one connection, so a transaction left open by a failed write would break every later write. Every read that decides a write runs inside that write's transaction, so a concurrent admin CLI process cannot change the decision in between.
- The built-in admin id (`hsync_server/auth_store/credentials.py::BUILTIN_ADMIN_ID`) is persisted in `clients.id`, embedded in its token and referenced by `bucket_members`; renaming it orphans an existing store (`bootstrap_admin` then reports accounts without a built-in admin, and `hsync_server/cli/buckets.py::bucket_create` cannot resolve the owner).

**Tombstones (`hsync_server/tombstones.py`)**
- Façade over the common `TombstoneStore`; causal merge (vector-clock dominance + content tie-break) and hashed keys are defined in the common model. TTL via `get_tombstone_ttl_days` → store `prune()`.
- **Pre-commit destination re-validation**, shared with the client's P2P master: `hsync_server/tombstones.py::deletion_marker_snapshot` and `::destination_mutation_since`. Upload and delta apply snapshot the destination before the body streams and re-check before the atomic `replace`; a destination deleted, renamed away or recreated meanwhile gets `409 destination_changed` and the temp artifact is discarded, so a commit never resurrects a removed name or clobbers a recreated file.

**History store (`hsync_server/history.py`, ADR-0057)**
- The server keeps one blob per path, so replaced/deleted content would be lost; history preserves it per bucket outside every served bucket (no peer sees it, wire protocol unchanged).
- `capture_file` returns `None` on any failure: a recovery copy must never abort the operation it protects. `prune` applies retention by age, then the oldest entries over the byte budget (counting recorded payload, not the record).
- Capture is hooked into `hsync_server/maintenance.py::delete_path_state` (before tombstone and unlink) and both publish paths (`hsync_server/api/files/upload.py`, `hsync_server/api/files/delta/apply.py`, before the atomic `replace`).
- A bucket's deletion removes its history directory too (`hsync_server/history.py::purge_bucket`), so a bucket re-created under the same name starts empty.
- Restore is not a store operation: `hsync_server/maintenance.py::restore_entry` republishes as a live, causally newer version (`hsync_server/maintenance.py::RestoreOutcome`).
- Contract lives in `hsync-common/hsync_common/models/history.py::HistoryEntry`; the window is `HSYNC_HISTORY_RETENTION_DAYS` (`hsync_server/config.py::get_history_retention_days`; `0` = `capture_file` keeps nothing and the sweep empties the store), its default and the size budget are the `HISTORY_*_DEFAULT` constants in `hsync-common/hsync_common/defaults.py`.
- Tests isolate the state dir (`tests/conftest.py::_isolate_config_accessors`); `tests/test_state_isolation.py` fails if a loaded module resolves the repository root again.

## See also

`hsync-common/llm-wiki/data-models.md`, [modules/infrastructure.md](modules/infrastructure.md).

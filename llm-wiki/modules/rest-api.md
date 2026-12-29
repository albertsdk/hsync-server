# HSYNC Server — REST API (`api/`)

Endpoints under `/api/v1` (`hsync-common/hsync_common/protocol/rest.py::REST_API_PREFIX`),
attached to `auth_router` (Bearer token) unless noted; `public_router` serves
health/time and the WebSocket only. The machine-readable contract is the generated
OpenAPI snapshot (`hsync-common/hsync_common/protocol/rest/openapi.json`); flow
diagrams are in `../docs/internal/architecture.md`.

## Map

| Area | Entry points | Role |
| --- | --- | --- |
| Buckets | `hsync_server/api/buckets.py::create_bucket`, `hsync_server/api/buckets.py::delete_bucket`, `hsync_server/bucket_provisioning.py::create_bucket` | create/delete; provisioning is the one path shared with the admin CLI |
| Upload | `hsync_server/api/files/upload.py::upload_file` | resumable multipart upload with causal arbitration |
| Download | `hsync_server/api/files/download.py::download_file` | descriptor-served stream, ranges, optional zstd |
| Listings | `hsync_server/api/files/list.py::get_files`, `::get_dirs`, `::get_upload_status`, `::get_tombstones`, `::post_tombstones` | streamed listings, resume probe, tombstone exchange |
| Rename / delete / metadata | `hsync_server/api/files/rename.py::rename_file`, `hsync_server/api/files/delete.py::delete_file`, `hsync_server/api/files/permissions.py::patch_file_permissions`, `hsync_server/api/files/symlinks.py::create_symlink` | zero-byte move, delete, chmod/touch, structural symlinks |
| Early transfer | `hsync_server/api/files/streams.py::open_stream`, `::write_stream_blocks`, `::commit_stream` | receive a file while it is still written (ADR-0070) |
| Staged uploads | `hsync_server/api/files/staged_upload.py::StagedUploadRoute` | receive a large upload straight into the bucket: resume (ADR-0011), one write, early readers (ADR-0071) |
| Delta | `hsync_server/api/files/delta/signatures.py::get_delta_signatures`, `hsync_server/api/files/delta/apply.py::delta_apply`, `hsync_server/api/files/delta/data.py::get_delta_data` | rsync-style block sync (`../docs/delta-transfer.md`) |
| Members / presence | `hsync_server/api/members.py::grant_member`, `hsync_server/api/presence.py::get_presence` | membership, owner transfer, connected/total counts |
| Admin | `hsync_server/api/admin.py::admin_router` | accounts (role included), buckets, history (paged by a position cursor, filtered by path); admin role only; bodies are the models in `hsync_server/api/admin_models.py` |
| Console session | `hsync_server/api/admin_session.py::create_session`, `::get_session`, `::delete_session` | admin token → session cookie for the web console (ADR-0067) |
| Operator views | `hsync_server/api/admin_server.py::get_overview`, `::get_config`, `::list_connections`, `::close_connection`, `::list_audit` | overview, redacted config, live WS sessions, audit trail; on `admin_router` |
| Release check | `hsync_server/api/admin_server.py::get_update`, `::check_update` | last answer (no request) and an on-demand GitHub lookup (ADR-0068) |
| Maintenance | `hsync_server/api/admin_server.py::prune_conflicts`, `::prune_backups`, `::prune_history` | remote form of `admin maintenance` / `admin history prune`; dry run unless the body says otherwise |
| Health / time | `hsync_server/api/health.py::root`, `hsync_server/api/health.py::get_time` | unauthenticated readiness/throughput probe and time authority |
| Shared helpers | `hsync_server/api/paths.py`, `hsync_server/api/limits.py`, `hsync_server/api/fs_metadata.py`, `hsync_server/api/http_utils.py`, `hsync_server/api/files/version_publish.py::record_published_version` | confinement, admission guards, permission wrappers, post-publish bookkeeping |

Route decorators use the shared path names in `hsync_common.protocol.rest`
(`REST_*`, `rest_bucket_template`, …); `REST_PATH_TEMPLATES` is asserted
byte-for-byte against the committed snapshot by
`hsync-common/tests/test_protocol_rest.py`, so server, snapshot and client
mirrors cannot drift. Per-route rate-limit classes come from
`hsync_server/config.py::get_rate_limit_default` and its siblings.

## Invariants & gotchas

**Authorization and enumeration**
- **Bucket creation is explicit.** Only upload auto-creates a missing bucket (`hsync_server/api/authz.py::ensure_bucket_access`); everything else uses `hsync_server/api/authz.py::check_bucket_access`, which answers 404 both for a missing bucket and for no membership (existence never leaks).
- Auto-create delegates to the same `bucket_provisioning.create_bucket` as `POST /buckets` and the admin CLI, with `enforce_quota=True`. A caller that loses a creation race gets `ConflictError` and only re-checks membership — it never rolls back a directory another writer created. Clients must create a bucket before syncing (the listing comes first).
- A non-admin may only target an immutable `client_id` in members endpoints (`hsync_server/api/members.py::_resolve_member_target`), so an owner cannot enumerate account names. `POST /members` answers uniformly for a missing or disabled target; `POST /owner` answers a disabled target with the same 404 as an unknown one — no account-state oracle.
- Error responses never expose absolute filesystem paths (bucket-relative paths, exception type names only); diagnostics stay in the log.

**Buckets (`hsync_server/bucket_provisioning.py`)**
- The per-account bucket quota is a **policy** cap, not a hard invariant: concurrent creations can land one bucket over. It is checked before `mkdir`; the admin CLI and admin create-on-behalf skip it.
- On ownership failure the orphan directory is removed with `rmdir` only — payload bytes are never deleted. When root creates a bucket (packaged admin CLI), the directory adopts the buckets root's uid/gid so the service user can write.
- Deletion (`hsync_server/auth_store/buckets.py::BucketsMixin.delete_bucket`) removes whatever the server holds for the bucket: membership rows, then `hsync_server/bucket_state.py::purge_bucket_state` under the bucket's tombstone + version locks, the preserved versions (`hsync_server/history.py::purge_bucket`) and the directory. A ghost (rows, no directory) is deleted the same way; a bucket with neither is a 404. A re-created bucket therefore starts with no state and no history. The cascade (`hsync_server/auth_store/accounts.py::AccountsMixin._remove_owned_bucket`) attempts every owned bucket, then raises one error naming the failures; `hsync_server/api/admin.py::delete_client` still closes the account's sockets.
- The REST delete runs the blocking `rmtree` + DB work on a worker thread; a concurrent delete that loses the race is 404, not 500. CLI deletion runs under `hsync_server/instance_lock.py::exclusive_state_access` and refuses while a server serves.

**Upload**
- `sha256sum` is a **required** well-formed digest: received bytes must hash to it (`hsync-common/hsync_common/hashing.py::verify_sha256_digest`) or the upload fails with `ChecksumMismatchError`.
- Filenames follow the portable policy shared with the client (`is_valid_filename`); the server never renames an upload (a renamed copy would stop matching the sender's). Engine-internal names and `*.hsync-part` are rejected.
- **Causal arbitration** (`hsync_server/arbitration.py::arbitrate_upload`, inside the per-file `FileLockManager` section): `accepted`/`accepted_conflict_won` → 201 with the recorded merged `version`; `superseded` → 409, bytes discarded; `conflict_lost` → 409, bytes preserved as a conflicted copy. The corrected-mtime tie-break (ADR-0023/0054) falls back to SHA-256 on missing/tied/within-guard values; the server's own clock trust never gates it.
- **Destination re-validation** before the atomic commit → `409 destination_changed` (rule in [../data-models.md](../data-models.md)).
- Compressed uploads are **not resumable** (`compressed=true` with `offset > 0` is rejected). The cap on expansion is the declared `size` (anti decompression-bomb) and a different decompressed size is rejected; decompression streams file→file on a worker thread.
- **Declared-size guard** (`hsync_server/api/limits.py::enforce_declared_size_cap`): a body that streams past the declared `size` is a 400 before the excess is written.
- Resumable append is **serialized per path** (lock on the partial file path; arbitration locks the final path, so the two never collide). If the partial file size differs from the probed offset (duplicate writer, or the completing writer already renamed it) the server keeps the partial file, writes nothing and answers `202` with the **true** offset (`hsync_server/api/files/upload.py::_resync_upload_response`, mirroring the P2P master); the client re-probes. In-flight temp files are dot-prefixed so listings never show them.
- Overflow-length names use shared sidecar naming (`hsync-common/hsync_common/transfer_paths.py::transfer_sidecar`); status, upload, delta, history and maintenance must resolve the same paths. Conflict-copy names are bounded by `hsync-common/hsync_common/models/arbitration.py::conflicted_copy_name`.
- **Replaced content** (`hsync_server/api/files/upload.py::_preserve_replaced`): under the per-path lock, right before the publish, the file being replaced gets a history entry and a snapshot with a per-request name (hard link, `copy2` fallback), restored if the publish fails and removed afterwards. Capturing before the body is received would miss a version published meanwhile.
- **Same-SHA branch**: identical content is not rejected — it updates timestamps and, on a permission divergence, applies the mode and rebroadcasts `modified` (`200`, no byte rewrite, no version bump); with no metadata change it stays `409 File already present`. Shared with the PATCH endpoint via `hsync_server/api/files/permissions.py::apply_metadata_to_existing_file`.
- **`PATCH …/files/permissions`**: metadata-only convergence recorded as a real causal version, so peers stop re-detecting the divergence; clients use it first for content-unchanged metadata uploads so a chmod/touch never re-sends bytes. Applying an mtime preserves the cached digest so the dedup skip still hits.
- Wire permissions are applied through the **confined-descriptor** helper `hsync_server/api/paths.py::chmod_within` (`O_NOFOLLOW` walk from the bucket root: a swapped parent cannot retarget the chmod), special bits stripped by `hsync-common/hsync_common/permissions.py::sanitize_remote_permissions`. The path-based setters in `hsync_server/api/fs_metadata.py` are for **server-owned** destinations only.
- Wire mtimes are clamped by the shared `hsync-common/hsync_common/clock.py::clamp_incoming_raw_mtime` on both apply paths (`hsync_server/api/file_utils.py::update_file_timestamp` and `hsync_server/api/files/permissions.py::_apply_mtime`), so they cannot diverge.
- Post-publish bookkeeping is shared with delta apply (`record_published_version`): invalidate **then** set the hash cache, clear the deletion marker, record the version, capture the broadcast model.

**Staged uploads (`hsync_server/api/files/staged_upload.py`, ADR-0011, ADR-0071)**
- FastAPI receives the whole form before the endpoint runs, into a spool file a lost connection deletes. So the route parses the form itself and swaps the spool of an uncompressed part of 1 MiB or more for a `.hsync-stream-*` staging file in the bucket root. `_StagingRequest._destination` repeats the access, size and path checks first; whatever fails there keeps the ordinary spool, and the endpoint reports it.
- With an `offset`, the matching partial file is **renamed** into the staging file, so it can have one writer only; `StagedUpload` then holds the complete file and the endpoint treats it as a fresh upload. The earlier bytes are hashed at the end: hashing them first would stall the sender past its timeout.
- A lost connection (or a `429`, counted only after the body) renames the staging file to `.hsync-part` (`StagedUpload.keep_for_resume`), under the storage quota. A complete one loses its last byte, because `upload-status` discards a partial file with nothing left to send.
- `_adopt_staged_upload` publishes the staging file itself, with no second write. A killed process leaves staging files, which startup removes.
- A new file is announced to the early readers. `StagedUpload.publish` runs after the rename and before the file event. Leaving the route discards what was not published, or suspends it when the body never completed.

**Early-transfer sessions (`hsync_server/api/files/streams.py`, ADR-0070)**
- Addressing, lease and staging belong to `hsync-common/hsync_common/stream_store.py::StreamStore`, shared with the p2p master; the server's instance is `hsync_server/stream_sessions.py::stream_sessions`. The final size is unknown, so size cap, quota and free space are checked on **every write**.
- Staging lives in the bucket root under a random name unrelated to the session id: whoever learns the name cannot write to the session. Sessions are in memory; `::remove_leftover_staging` clears their files at startup.
- A commit publishes through the upload's `hsync_server/api/files/upload.py::arbitrate_publish_upload` with `create_only`: an existing destination or any outcome other than `accepted` is a 409 without a conflicted copy, because the sender repeats the file as an ordinary upload. Parent directories are created only right before the rename, so an unfinished session never propagates a folder.
- Early reads (ADR-0071) go through `hsync_server/stream_sessions.py::stream_reads`, a separate id and a separate concurrency limit, so they never take a download slot. The manifest is stored **before** the file event is broadcast: a reader that reacts to the event must find it.
- The block body is raw, so `hsync_server/main.py::_LARGE_BODY_SUFFIXES` must list the route or the metadata cap refuses it.

**Download**
- Readers always get a **complete** file: atomic `replace` means old or new inode, never partial.
- **Described and served from one descriptor** (`hsync_server/api/files/download.py::_open_serving_file`): `fstat`, hash exactly that length (`hsync-common/hsync_common/hashing.py::digest_of_descriptor`), stream the same range from the same descriptor — header and body always describe one version (ADR-0063). The cached digest is used only for that descriptor's identity (`hsync_server/hashes.py::get_sha256_hash_for_stat`).
- The open is descriptor-relative (`hsync-common/hsync_common/path_validation.py::open_within`, `O_NOFOLLOW|O_DIRECTORY` for parents), so a parent swapped for a symlink after validation cannot redirect the read. A symlink whose target stays in the bucket is served transparently; one that escapes is a 400. Symlinks replicate structurally (WS `symlink`, `POST /symlinks`), never through this endpoint.
- Streams are **budgeted** (`hsync_server/api/files/download.py::_acquire_download_slot`, released in `::_stream_with_slot`): an exhausted budget is `503` + `Retry-After`, because rate limiting alone does not stop slow readers from pinning descriptors.
- Ranges use `hsync-common/hsync_common/http_range.py::parse_range_header`: `206` with the whole-file checksum; unsatisfiable → `416` and the client restarts. Compression is chosen only when no range was requested.
- **Coding contract** (ADR-0010): the body carries only `identity` or `Content-Encoding: zstd`; the route (and delta data) is excluded from `TransferAwareGZipMiddleware` — clients abort on any other coding and chunked gzip would invalidate resume offsets.

**Listings (`hsync_server/api/files/list.py`)**
- `/files` and `/dirs` are **streamed** (`hsync-common/hsync_common/listing.py::iter_json_array`) from a generator iterated on a worker thread, in deterministic per-directory path order (not globally sorted). A mid-walk failure truncates the array into invalid JSON so a consumer fails loudly instead of acting on a partial listing.
- Hidden/sentinel/`.hsync-part` files and file symlinks whose target escapes the bucket are skipped (`secret -> /etc/passwd` never leaks its hash). Directories carry no hash and appear only in `/dirs`, which feeds download-only directory-permission convergence.
- `upload-status` is also served by p2p masters (`hsync-client/hsync_client/p2p/endpoints/upload.py::_UploadEndpointsMixin._handle_upload_status`, Android `P2PServer.kt`), so resume logic is mode-agnostic.
- `POST /tombstones` reads its body with a cap (`hsync_server/api/http_utils.py::read_request_body_capped`); oversize is 400.
- Offload exceptions, on purpose: upload and delta apply capture broadcast metadata on a worker thread **inside** the per-path lock section; the pre-delete hash and permission-only read stay synchronous — offloading would open a loop window in which a same-path upload could mix generations into tombstone/event metadata.

**Writes into a tree being deleted** are refused with `409` (`ConflictError`, "Path is being deleted") by upload, delta apply, rename destination and symlink (`hsync-common/hsync_common/deletions.py::covered_by_tree_delete`); transient, the peer re-offers after the removal. Publisher side: [websocket.md](websocket.md).

**Rename (`hsync_server/api/files/rename.py::rename_file`, ADR-0044)**
- Same contract as the p2p master, so one request shape covers both transports. Endpoints resolve with `resolve_final=False` (final component never dereferenced); a symlink source is 400; a move carrying a relative link out of the bucket is 400 (`hsync-common/hsync_common/path_validation.py::links_stay_confined`).
- `dst` must not exist (409, never overwrite); a stale `expected_sha256` is 409 and the caller falls back to upload. Check + move has no `await` in between, so it is atomic on the single loop.
- `hsync_server/rename_state.py::move_and_record` journals the move in the state DB **before** replacing the path; `recover_pending_renames` settles pending moves at startup by file identity. The journal holds plaintext relative paths (a DB backup can retain them) whereas the tombstone API exposes hashed paths.
- A rename is not an edit: the stored clock is carried unchanged (`hsync_server/versions.py::move_version`); source tombstones via `hsync_server/tombstones.py::record_path_deletion` / `::record_deletion_tree`; stale destination markers cleared. A `renamed` event goes to every peer; offline peers pair delete+download client-side.

**Delete (`hsync_server/api/files/delete.py::delete_file`)**
- Removes one entry, never a directory (`400`, the bucket root included). The check, the history capture and the unlink run on a worker thread under the per-path lock (`hsync_server/file_lock_manager.py::path_lock`).
- A symlink path deletes the **link**, never its target. A link exists even when its target does not: REST, `hsync_server/maintenance.py::delete_path_state` and the WS handler all test `is_symlink() or exists()` (dangling links are real entries, tombstoned without reading the target). The returned model is `None` for a dangling link, so it converges through the marker, not a broadcast. Mirrors `hsync-client/hsync_client/p2p/endpoints/mutation.py::_MutationEndpointsMixin._handle_delete`.
- Directories carry no tombstone and converge through **absence**: leaving an emptied shell would advertise it back and the deleting peer would re-create it. An intentional empty folder holds a `.hsynckeep`, so it survives the prune; the bucket root is never removed.

**Delta (`hsync_server/api/files/delta/`)**
- Delta apply **refuses symlink paths** (400): a delta patches content, never turns a link into a regular file. Metadata is validated once, before the body streams, by `hsync_server/api/files/delta/apply.py::_parse_delta_request` using `hsync-common/hsync_common/models/delta.py::parse_delta_apply_request` (shared with the p2p master).
- `vclock` must be decoded before `arbitrate_upload`: the raw string parses to an empty clock, so every delta would look `superseded`. A file that already matches `new_sha256` is an idempotent 200 `already_applied`.
- Token budget: a full store (global or per account) returns `200` with the `delta_budget_exhausted` refusal (`hsync-common/hsync_common/delta/plan.py::DeltaRefusalReason`), never a 5xx, so the client falls back to a full download. Caps: `hsync_server/api/files/delta/tokens.py`.
- Concurrency: applies serialize per file (`FileLockManager`, acquired before the base race check, released after the atomic rename, so concurrent applies never share a `.delta.hsync-part`). Signature/match/compress/token work runs on worker threads; `_signature_cache` and `delta_token_store` are cross-thread by design and lock-guarded (`tests/test_concurrency_hardening.py`).
- Apply result size is bounded by the upload cap and free-space reserve (`hsync_server/api/limits.py::enforce_size_cap`) plus the storage quota; otherwise N copy ops could amplify a small request into a disk-filling write. Literal and decompressed staging are reserved **as they grow** and the output again after staging, so every co-resident file is counted (`hsync_server/api/files/delta/apply.py::_park_literal_payload`).
- Signature batch bodies are capped by streaming (`hsync_server/api/files/delta/signatures.py::_MAX_SIGNATURES_BODY_SIZE`); body-size middleware: [infrastructure.md](infrastructure.md).

**Health and time**
- `GET /health?size=` returns NUL bytes (bounded by `hsync_server/api/health.py::HEALTH_MAX_PROBE_BYTES`) for client throughput autotune; sized probes are budgeted per client network and answer 429 + `Retry-After`, which the client reads as "no seed".
- `GET /api/v1/time` answers `hsync-common/hsync_common/models/time.py::TimeSyncReply` with `reference="server"`; the p2p master answers the same body (`hsync-common/docs/p2p-protocol.md`, *Time authority*). `tests/test_openapi_contract.py` pins route ↔ SSOT.

**Presence**: `{connected, total}` — non-admin members vs members with a live socket **on this process**; same pair as the WS `presence` frame ([websocket.md](websocket.md)).

## Cross-repo contracts

- Paths, models and OpenAPI: `hsync-common`; a REST change updates the snapshot, fixtures, client mirrors (`hsync-client`, `hsync-android`) in one task.
- Desktop bucket creation: `hsync-desktop/hsync_desktop/engine/probes.py::create_server_bucket`.

## See also

[websocket.md](websocket.md), [infrastructure.md](infrastructure.md), [../data-models.md](../data-models.md), `../docs/api.md`, `../docs/delta-transfer.md`.
- Refusals of the admin and membership endpoints carry a stable `details.reason` slug next to the English message (`hsync_server/exceptions.py::ConflictError`, `hsync_server/api/responses.py::conflict_error_response`): the console translates the slug, so a new refusal the console should explain needs a slug and a console text (`webui/src/lib/errors.ts`).
- Self-targeted account changes (disable, delete, role) are refused in `hsync_server/api/admin.py`; the store refuses removing or demoting the built-in admin and leaving no usable admin (`hsync_server/auth_store/accounts.py::AccountsMixin._assert_not_last_active_admin`: active **and** unexpired), for the CLI as well.

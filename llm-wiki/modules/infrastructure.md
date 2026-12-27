# HSYNC Server — Infrastructure & cross-cutting

Config, auth, rate limiting, TLS, hash cache, compression, errors, logging,
quota, history and maintenance. Most leaf helpers wrap `hsync_common`; check
there first.

## Map

| Component | Entry points | Role |
| --- | --- | --- |
| Config | `hsync_server/config.py::Settings`, `hsync_server/config.py::get_settings`, `hsync_server/settings_overrides.py::CATALOGUE` | pydantic-settings, all knobs are `HSYNC_*` (environment, then console overrides, then defaults); read through typed `get_*` accessors, never `Settings` directly; an invalid value ends every CLI command with one line (`hsync_server/__main__.py::run`, `hsync_server/config.py::describe_settings_error`), and `hide_input_in_errors` keeps the admin key out of the error |
| Auth | `hsync_server/auth.py::verify_api_key`, `hsync_server/auth.py::verify_token`, `hsync_server/auth.py::require_admin` | token verify, admin gate |
| Activity samples | `hsync_server/activity.py::ActivityRecorder`, `hsync_server/activity.py::run_periodic_sampling` | one hour of 30 s samples (connections, sync requests, 5xx, free disk) behind `GET /admin/activity` |
| Console sessions | `hsync_server/admin_sessions.py::AdminSessionStore`, `hsync_server/auth.py::verify_session`, `hsync_server/webui.py` | in-memory console sessions, cookie + CSRF verify, SPA serving (ADR-0067) |
| Rate limiting | `hsync-common/hsync_common/net.py::source_budget_key`, `hsync_server/rate_limiter.py::AuthAttemptLimiter` | per-network budgets |
| Body admission | `hsync_server/middleware.py::PreAuthBodyMiddleware`, `hsync_server/middleware.py::MaxRequestSizeMiddleware` | auth and caps before a body is parsed |
| TLS | `hsync_server/ssl_utils.py::ensure_certificates`, `hsync_server/cli/tls.py::tls_rotate` | persisted self-signed identity |
| Hash cache | `hsync_server/hashes.py` | bounded in-memory SHA-256 cache |
| Compression | `hsync_server/compression.py::async_compress_stream` | off-loop zstd |
| Errors / logging | `hsync_server/error_handlers.py`, `hsync_server/exceptions.py`, `hsync_server/logger.py` | envelope, status map, loguru |
| Quota | `hsync_server/storage_quota.py::enforce_storage_quota` | per-account storage cap |
| Locks / arbitration | `hsync_server/file_lock_manager.py::FileLockManager`, `hsync_server/versions.py`, `hsync_server/arbitration.py::arbitrate_upload` | per-path serialization, causal decision |
| Maintenance | `hsync_server/maintenance.py`, `hsync_server/history.py`, `hsync_server/history_maintenance.py`, `hsync_server/state_maintenance.py` | sweeps, history, vacuum |
| Metrics | `hsync_server/metrics.py::metrics_endpoint` | Prometheus, delta metrics |
| Release check | `hsync_server/update_check.py::check_now`, `hsync_server/update_check.py::run_periodic_check` | newest GitHub release for the console (ADR-0068) |

## Invariants & gotchas

**Configuration**
- `min_free_disk_space` is stored in **bytes** but its env value is a size string with a unit (`HSYNC_MIN_FREE_DISK_SPACE=500MB`, parsed by `hsync-common/hsync_common/format.py::parse_size`): a bare non-zero number is rejected (it would be silently read as bytes); `0` disables. The client's equivalent is in MB — don't mix.
- **Fail-closed exposure**: `host` defaults to loopback; `main` refuses cleartext (TLS off) on a non-loopback bind unless `allow_plaintext` is set — the only sanctioned use is a backend reachable solely through a TLS terminator. The container image binds `0.0.0.0` in its own namespace and `docker.sh` publishes the plaintext port on loopback only. Enabling `enable_docs` on a non-loopback bind logs a warning.
- Packaged installs: the conffile `SYSTEM_CONFIG_FILE` is loaded by `hsync_server/__main__.py::_load_system_env_file` for serve and `admin` alike; an explicit `--env-file` replaces it, a source checkout never reads it, and an unreadable (root-only) conffile stops a CLI run instead of silently using defaults. The unit's daemon runs as `_hsync-server` and lets systemd read the file as root, so its own failed read is tolerated when settings are already injected (`hsync_server/__main__.py::_config_injected_by_systemd`).
- **Sources, in order**: environment (an env-file is loaded into it, existing variables win), the console's `<state_dir>/settings.json` (`hsync_server/config.py::_ConsoleOverridesSource`, file I/O in `hsync_server/settings_overrides.py`), defaults. `hsync_server/settings_overrides.py::CATALOGUE` lists every `Settings` field with its group, whether the console may change it and whether it applies `live` (read through a getter on each use) or at `restart` (read at import or startup, or cached per bucket); a field missing from it fails `tests/test_settings_overrides.py`. Only editable fields are read from the file, so a hand-edited critical key is ignored. The file path comes from the environment's `HSYNC_STATE_DIR` (`hsync_server/config.py::overrides_path`), never from the file itself. Pending restarts compare against `hsync_server/config.py::mark_running`, taken in the lifespan; the accessors of editable `restart` settings read that snapshot (`hsync_server/config.py::_startup_settings`), so code that asks per request does not see a change before the restart. Command-line options are exported to the environment at startup (`hsync_server/config.py::export_options`), so the settings report what the process runs with. `PATCH /admin/config` validates the merged values through `Settings` before writing, so a saved value can always be loaded at the next start.
- `main` rejects a missing buckets directory before uvicorn starts, so the hash-cache preload never meets a bad path. Admin key validity is enforced at load.
- Response disclosure: version headers are off unless `HSYNC_EXPOSE_VERSION_HEADERS` (protocol enforcement does not depend on it); the uvicorn banner is disabled; no error body echoes a build identifier.
- Delta worthwhileness is client-side (`hsync_common` constants), so the server has no min-size/ratio knobs.
- Test isolation: modules import accessors by name, so patching `config` alone leaves aliases pointing at the checkout; `tests/conftest.py::_isolate_config_accessors` rebinds them and `tests/conftest.py::no_tests_touch_real_repo_state` fails any test that mutates the checkout's `state/` or `buckets/`.

**Authentication**
- Tokens are `hs_<id>_<secret>`; every request reads the account row, compares the secret's SHA-256 in constant time (`hsync_server/auth_store/credentials.py::_verify_secret`) and checks status/generation/expiry. No token cache: a rotated-out key stops working at the next request. Only `key_prefix` is logged.
- Failed verifications (malformed token, unknown account, wrong secret) are charged to `hsync_server/rate_limiter.py::auth_attempt_limiter`; once spent, the failure becomes `AuthRateLimitedError`. A valid token is never charged or refused. `verify_token` takes `client_key` and is shared by `verify_api_key`, `PreAuthBodyMiddleware` and the WS handshake, so all three share one budget.
- An admin token from outside `get_admin_networks` is refused (`hsync_server/auth.py::admin_network_allowed`): 403 on REST, close 4003 on WS. The CIDR list is validated at load so a typo never opens the admin API. `client` tokens are unaffected.
- **Console sessions** (ADR-0067): `verify_api_key` falls back to `verify_session` only when no Bearer is sent, so a token always wins over a cookie. The registry keeps the SHA-256 of the session id, never the id; it bounds count and lifetime only. Account liveness, role and the key generation captured at login are re-read on every request, and a refused session is revoked, so re-enabling an account never revives it. Unsafe methods compare `HEADER_ADMIN_CSRF` in constant time. A request with `HEADER_ADMIN_BACKGROUND: 1` is a refresh the page made on its own: `AdminSessionStore.lookup(touch=False)` leaves the idle deadline alone, so polling never keeps an unattended console signed in. In-memory is sound only because one process serves a state dir (`hsync_server/instance_lock.py::acquire_instance_lock`).
- The console network gate (`hsync_server/auth.py::console_network_allowed`) is stricter than the token rule: an empty `get_admin_networks` means loopback, not everywhere, because any browser on the network can load the page. Login checks it before verifying the token, so a refused network never spends or probes the auth budget.
- **Activity samples** (`hsync_server/activity.py`): in memory and per process by design (a restart starts a new hour; Prometheus is the long-term store). Counters and the ring are touched only from the event loop, so they take no lock. `is_counted` excludes `/api/v1/admin/*`, the console and `/health`, so the console's own polling never shows up as client traffic. A failed sample is logged and skipped.
- **Audit trail** (`hsync_server/audit.py`): the middleware `setdefault`s `scope["state"]` before routing so the dict the auth dependencies write into is the one it reads, whatever scope copies the routing layers make. `is_audited` decides from method + concrete path + actor role (bucket/membership routes count only for an admin actor); bodies and tokens are never recorded: a handler names what its body asked with `hsync_server/audit.py::note` (stored as the row's `detail`; a dry run and a deletion differ there), never a secret. A failed audit write is logged, never turned into a 5xx: the request already ran. Rows carry no FK (`hsync_server/auth_store/audit.py::AuditMixin`), so the trail outlives deleted accounts.
- **Operator views** read the served certificate from `hsync_server/server_info.py::served_certificate`, recorded by `hsync_server/__main__.py::_record_served_certificate` at bind: the file on disk may already be a rotated identity that only a restart serves. Under `HSYNC_RELOAD` the worker process has no record (the overview reports `null`).
- Admin maintenance endpoints call the same functions as the CLI (`hsync_server/maintenance.py::prune_conflicted_copies`, `::prune_orphaned_backups`, `hsync_server/history_maintenance.py::prune_now` with `::bounds_with`) off the loop, and default to a dry run. Like the CLI, a prune emits no WS events: peers learn deletions from tombstones.
- `hsync_server/webui.py::_resolve_asset` confines assets by resolving and checking containment, which refuses `..` and escaping symlinks; extension-less misses get `index.html` (client-side routes), a miss with an extension is a 404. The CSP has no `unsafe-inline`: the SPA must not inject `<script>`/`<style>` elements.
- Every bucket directory path comes from the one validated helper `hsync_server/api/authz.py::bucket_path` (`::bucket_or_404` adds the 404), so a malformed name is the same 400 everywhere.

**Rate limiting**
- Budget keys collapse IPv6 to `/64` (a host owns a whole `/64`, so per-address keys would be free to rotate); every per-IP limit uses `hsync-common/hsync_common/net.py::source_budget_key`. The auth budget adds an aggregate per `/48`; the `/64` is charged first so a refused attempt never drains the `/48`. Exhausted → `AuthRateLimitedError` (429 + `Retry-After`). `AuthAttemptLimiter` is locked: called from worker threads and the loop.
- Client IP honors trusted proxies using the rightmost untrusted `X-Forwarded-For` hop (`hsync_server/rate_limiter.py::_rightmost_untrusted_hop`), so a client-supplied prefix cannot spoof it.

**Body admission (`hsync_server/middleware.py`)**
- `PreAuthBodyMiddleware` authenticates a transfer body **before** FastAPI reads it (the framework spools forms before resolving `verify_api_key`). It is fail-closed for every body that can reach the large cap (`hsync_server/middleware.py::carries_transfer_payload`), answers exactly what the dependency would (401 without reading a byte), and an exhausted auth budget answers `429` `HSYNC-1011`. The endpoint verifies again afterwards (cheap: a SHA-256 and a row read).
- `hsync_server/http_protocol.py::HeaderDeadlineH11Protocol` (passed to `uvicorn.run` as `http`) closes a connection whose request head is not complete 30 s after it opened or after the previous response: uvicorn's own keep-alive timer restarts on every byte, so trickled headers held sockets forever (slowloris). The body is the stall deadline's job.
- `MaxRequestSizeMiddleware` applies two caps by content type: multipart gets the large cap, everything else the small metadata cap, except `large_body_suffixes` (delta signature batch, blocks of a transfer session). Declared `Content-Length` over the cap → 413 immediately; chunked bodies abort mid-stream. `_RequestBodyTooLarge` subclasses `BaseException` so FastAPI's body-parse `except Exception` cannot swallow it into a 400. Every body with the large cap (multipart or a `large_body_suffixes` path; the JSON batch is parsed whole in memory) also takes an in-flight slot (exhausted → `503` + `Retry-After`); a stalled receive → `408` `HSYNC-1009`. `0` disables a cap/budget/deadline.

**TLS (`hsync_server/ssl_utils.py`, ADR-0037)**
- Shared service-identity model: ECDSA P-256, unencrypted `0600` key in a `0700` dir, long validity, written by `hsync_common.ssl_utils.write_pem_keypair`. Authentication is by **fingerprint pinning**, so no key password. The pair is persisted so the fingerprint is stable across restarts.
- Built-in TLS is hardened by `hsync_server/ssl_utils.py::harden_tls_context` (via `get_ssl_config`): TLS 1.2 minimum, and over 1.2 only the ECDHE + AEAD suites of `hsync_server/ssl_utils.py::TLS12_CIPHERS`.
- Two topologies: behind a TLS-terminating proxy (TLS off here, `TRUSTED_PROXIES` gates `X-Forwarded-For`) or built-in TLS on a trusted LAN. Clients always use `https://`/`wss://`.
- `admin tls rotate` re-reads what it wrote and verifies the pair (`hsync_server/cli/tls.py::tls_rotate`); an explicit `HSYNC_SSL_CERTFILE`/`KEYFILE` is refused. Rotation is **explicit, not hot**: a running server keeps the certificate loaded at bind, so the operator restarts and verifies the *served* fingerprint (`hsync trust server fingerprint <host>`). `admin tls fingerprint` reads the persisted file and is not a served-certificate check. Startup warns near expiry.

**Hash cache (`hsync_server/hashes.py`)**
- Bounded LRU keyed by every path listed or accepted (unbounded would grow with the file population); a fresh or moved file is only ever a miss, never a wrong result. A digest is served **only while the file's current identity matches** the captured one; a changed/vanished file drops the entry.
- Download uses the identity-explicit pair (`get_sha256_hash_for_stat`/`set_sha256_hash_for_stat`): a digest is used and stored only for the identity of the descriptor it serves, and a miss for an older descriptor never evicts the current entry.
- The startup preload stats each file **before** hashing, so a change during a long hash leaves an entry the next check rejects instead of a fresh identity with a stale digest.
- Every access is serialized by `_hashes_lock`: listing lookups run in anyio worker threads while the loop mutates the map, and LRU touch/evict are compound operations.
- `register_sha256_cache_provider` (called from `hsync_server/main.py::_serve` before the preload) installs this cache as hsync-common's `File.get` provider so listings share it. Listing `(size, sha256sum)` pairs are coherent by construction (ADR-0063, `hsync-common/hsync_common/models/file.py::File.get`); a server path that attributes a digest to bytes it did not just read (e.g. rename priming the destination) is only as trustworthy as that attribution — every write path here publishes atomically and owns the bytes it stores.

**Compression (`hsync_server/compression.py`)**
- Compressed downloads run **off the event loop** on a dedicated CPU-sized pool (`hsync_common.runtime.effective_cpu_count`, cgroup-aware), never the shared default executor. A worker is held only while a batch compresses, **never while the consumer is parked on socket backpressure**, so a small pool serves many slow downloads without starvation. Batch size stays small on purpose: the consumer sees nothing until the whole batch compresses, so a larger batch raises first-byte latency.
- Each call owns its `ZstdCompressor` (instances are unsafe to share across interleaved operations; a module-level compressor is forbidden); `write`/`close` are awaited one at a time. The single-frame header embeds the uncompressed size so one-shot client/Android decompression works; memory is one batch per transfer.
- The delta literal payload is matched into a temp file (`hsync_common.delta::BoundedLiteralSink`) and compressed file→file, then adopted by `hsync-common/hsync_common/delta/token_store.py::DeltaTokenStore.issue_from_file` with an atomic `os.replace` — a multi-GB literal is never resident in RAM.
- Decompression is capped and streaming (`hsync-common/hsync_common/compression.py::decompress_file_to_file`, fsync'd, run via `asyncio.to_thread`).

**Errors and logging**
- Exceptions descend from `hsync_server/exceptions.py::HSyncError`; `EXCEPTION_STATUS_CODES` maps them to HTTP. 404/405 answer `{"error": …}` (the `Allow` header is preserved); other `HTTPException`s keep FastAPI's `{"detail": …}` body and headers (401 + `WWW-Authenticate`). The validation handler returns a generic envelope; field-level `validation_errors` stay in the log. A would-be 5xx whose exception chain holds a full disk (`hsync_common.disk.is_disk_full`: ENOSPC, EDQUOT, `SQLITE_FULL`) answers 507 `HSYNC-4004`, the same refusal the free-space guard gives before a write; a 4xx keeps its own status.
- An unwritable `HSYNC_LOG_FILE` becomes a one-line CLI error in `main`, not a loguru traceback. Timestamps use the configured IANA timezone. Log labels, colorization and markup escaping come from `hsync_common.labels`/`hsync_common.logger` (no server-local label table), so lines look like the client's. Request ids: `hsync_server/logger.py::get_request_id`, set by `RequestIdMiddleware`.
- uvicorn's startup and access lines go through the same loguru sinks: `hsync_server/logger.py::setup_logging` routes the `uvicorn*` loggers, and `hsync_server/__main__.py::main` passes `log_config=None` so uvicorn does not install its own formatter over them at startup. With auto-reload the serving child never ran the CLI, so `hsync_server/main.py::_serve` calls `setup_logging` there (`hsync_server/logger.py::logging_configured`).
- A console value the environment overrides stays in `settings.json` (`hsync_server/api/admin_server.py::_apply_update_locked`), so it applies again once the variable is removed.

**Path validation**: all primitives come from `hsync_common.path_validation`; the server keeps no local copy. Per-bucket confinement is `hsync_server/api/paths.py::resolve_within_bucket`, endpoints use `::require_within_bucket` (→ `InvalidPathError`, 400).

**Storage quota (`hsync_server/storage_quota.py`)**
- `StorageQuotaExceededError` is **403** because the client does not retry 4xx. The bucket **owner** is charged whichever member writes; no-op when the quota is 0, growth non-positive, or the owner is an admin.
- Bucket sizes are a TTL cache over an lstat walk that skips only reserved engine names (so an upload's `.part` temp is never charged twice and no client-uploadable name escapes the count); the bytes of open transfer sessions are added separately (`StreamStore.staged_bytes`), because they grow for hours before the commit; a hard-linked inode counts once. Concurrent writers can overshoot by one TTL window — a policy cap, not a hard disk guard (that is `hsync_server/api/limits.py::ensure_disk_space`).
- Callers check the declared size early, then settle inside the arbitration critical section with `hsync_server/api/files/_conflicts.py::arbitrated_growth` (conflict keeping both → full size, superseded → nothing, overwrite → the difference).

**File lock manager**
- Per-path `asyncio.Lock` registry serializing the arbitration critical section (read store → decide → write → record) for upload and delta apply (ADR-0022). Bounded: idle, unreferenced locks are evicted, never while a coroutine still claims one (refcount), so two coroutines can never contend on different lock objects for one path (`hsync_server/file_lock_manager.py::FileLockManager.acquire`).

**Versions and arbitration**
- `hsync_server/versions.py` wraps `hsync_common.models.version.SyncStateStore` per bucket (lazy, fork-safe connection; per-bucket `RLock`). Rename moves entries without ticking a clock; a directory rename remaps via a destination-tree walk because store keys are `sha256(relpath)` and a prefix remap cannot be derived from the store. `hsync_server/versions.py::get_server_cid` persists a reserved server node id for out-of-band edits (ADR-0022).
- The decision pipeline is the shared `hsync-common/hsync_common/models/arbitration.py::arbitrate_upload_for_store` (also used by the client's P2P master); the server module binds it to the per-bucket store, server cid and immediate save. `hsync_server/api/files/_conflicts.py::plan_conflict_rejection` is the shared rejection plan (`superseded`: discard; `conflict_lost`: preserve as the canonical conflicted copy, never naming the temp artifact).

**Storage maintenance (`hsync_server/maintenance.py`)**
- Sweeps are shared by the REST delete path and `admin maintenance`. Conflicted-copy pruning goes through `delete_path_state` so tombstones and versions never desync. `prune_orphaned_backups` **skips a snapshot whose primary is missing**, because download serves it as the last complete copy.

**History (`hsync_server/history.py`, ADR-0057; contract in [../data-models.md](../data-models.md))**
- `capture_file` hardlinks the source (copy fallback across volumes); the copy stays valid **only** because both capture hooks publish a new inode atomically (`.part` + `replace`) — an in-place rewrite of a live file would also rewrite the preserved bytes.
- `prune` evicts the oldest entry of the bucket holding the most bytes first, so one tenant's churn cannot evict another's history; an unparsable entry is charged its directory size and reclaimed first.
- Restore (`hsync_server/maintenance.py::restore_entry`) merges the deletion marker's clock and any surviving version clock before ticking under the server cid, so the restored path is causally *after* the deletion; it keeps the entry, never replaces a symlink, and `overwrite=True` captures the replaced content first. The admin REST endpoints delegate to the same function. `restore --json` exits 0 for every status.
- Retention is policy, not an operator habit: `hsync_server/history_maintenance.py::run_periodic_prune` sweeps at startup and periodically on a worker thread, logging failures instead of ending the loop; bounds come from `hsync_server/history_maintenance.py::default_bounds`.

**State-DB maintenance (`hsync_server/state_maintenance.py`, ADR-0025)**
- Full `VACUUM` at startup/shutdown is safe only because no request is in flight; the startup one is gated on the freelist size. `run_periodic_incremental_vacuum` runs on a worker thread; the lifespan starts and cancels both tasks.

**Release check (`hsync_server/update_check.py`, ADR-0068)**
- Discovery only, through `hsync-common/hsync_common/releases.py::fetch_latest_release` on the pinned `hsync_server/update_check.py::LATEST_RELEASE_URL`; nothing is downloaded. The answer is in memory, so a restart is the startup check.
- The loop polls the live `HSYNC_UPDATE_CHECK` every minute and asks GitHub only when `CHECK_INTERVAL_S` passed since the last answer (monotonic clock), manual ones included; an attempt that raises spends the interval too, so a broken lookup never retries every tick. Concurrent `check_now` callers share one shielded task.
- Off by default: it is a request to a third party (github.com), and the tests never enable it without replacing the lookup.

**Metrics**: Prometheus delta metrics live in `hsync_server/metrics.py`; `/metrics` is admin-only because the exposition aggregates every tenant.

## See also

[rest-api.md](rest-api.md), [websocket.md](websocket.md), [../data-models.md](../data-models.md), `../docs/` (configuration reference).

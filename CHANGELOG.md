# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Device names: the web console (**Connections**), `GET /api/v1/admin/connections` (`device_name`) and the session log lines show the name each device declares next to its CID. Other clients never receive it.
- `HSYNC_RATE_LIMIT_AUTH` (default `30/minute`) budgets full token verifications per client network over REST and WebSocket (`429` `HSYNC-1011` / close `1013`).
- `HSYNC_MAX_STORAGE_PER_ACCOUNT` caps the total size of an account's owned buckets (`403` `HSYNC-3006`; off by default).
- `HSYNC_ADMIN_ALLOWED_NETWORKS` restricts admin tokens to the listed CIDR networks.
- `PATCH /api/v1/admin/clients/{client_id}/role` and `hsync-server admin client set-role` make an account an admin or a client; demoting the last usable admin needs `--force` (CLI only).
- Admin refusals carry a stable `details.reason` slug (`last_admin`, `self_action`, `builtin_admin`, `owns_buckets`, …) next to the English message.
- Web console: role changes, a key expiry by number of days or by date, the built-in admin marked as such, refusals in the console's language, a paged history with a server-side path filter, and dashboard alerts for expired keys, ghost buckets and settings waiting for a restart.
- Admin audit records say what the request asked (a dry run or a deletion, the settings changed, the target), never a secret.
- `HSYNC_RATE_LIMIT_BUCKET_PROBE` (default `10/hour`, environment only) budgets, per account, the bucket names refused because another account holds them; past it every bucket creation from the account answers `429` `HSYNC-1012`.
- `HSYNC_HISTORY_RETENTION_DAYS` (default `7`, also in the web console) sets how long the content of replaced and deleted files is kept; `0` keeps none and removes what is stored.
- Early transfer of large files: clients that enable it send a new file while it is still being written, and receive one while it is still arriving. The file appears in the bucket only when complete. `HSYNC_RATE_LIMIT_STREAM` (default `1200/minute`) limits the requests.

### Changed

- The WebSocket `auth` frame requires the device name as `label`; a missing or invalid one is refused with `invalid_label` (close `4000`). Update the clients together with the server.
- `/metrics` requires an admin token.
- Per-client limits key IPv6 clients by `/64`; token verifications are also budgeted per IPv6 `/48`.
- Every authentication entry point waits at most `HSYNC_PREAUTH_KDF_WAIT_SECONDS` for a scrypt slot; pending WebSocket handshakes hold a capped slot pool.
- History pruning evicts from the bucket holding the most history first.
- Delta download tokens are capped per account; past the share the server answers the `delta_budget_exhausted` refusal.
- `GET /health?size=` probes are limited per client network (`429`).
- WebSocket frames are capped at the shared 2 MiB limit.
- `GET /api/v1/admin/buckets/{bucket}/history` answers by page (`limit`, `cursor`, `q` path filter) with `total` and `next_cursor`.
- `admin bucket delete` and `DELETE /api/v1/buckets/{bucket}` delete a ghost bucket (directory missing on disk) like any other.
- An admin cannot delete or change the role of their own account over the API; the built-in admin can be disabled but not deleted or demoted.
- The last-admin guard counts only active admins whose key has not expired.
- `expires_at` must be in the future when creating an account, rotating a key or setting an expiry.
- `HSYNC_RATE_LIMIT_ADMIN` and `HSYNC_RATE_LIMIT_AUTH` are set only in the environment, never from the console.
- `HSYNC_TRUSTED_PROXIES` defaults to `127.0.0.1,::1` and alone decides whose `X-Forwarded-For` is honoured; uvicorn no longer applies forwarded headers itself.
- The overwrite snapshot is named `<path>.backup.part.part` (it was `<path>.backup`), a name no peer can upload: a user file called `*.backup` is ordinary content.
- API responses are gzipped at zlib level 6 instead of 9: about 40% less event-loop CPU on a large file listing for a body about 0.4% larger.
- The request-id, version and rate-limit middlewares are pure ASGI: light requests are 7–25% faster.
- `POST /buckets` answers `409` with `reason` `bucket_exists` for a bucket the caller may use and `bucket_unavailable` for one another account holds.
- The client budget key is memoized: the per-request rate-limit gate no longer parses the address each time.
- Dependencies: fastapi 0.168, uvicorn 0.58 and python-multipart 0.0.37, which parses hostile multipart bodies faster and refuses malformed ones. The access log shows the request path as the client sent it (`%2F` stays encoded).
- Dependencies: cryptography 51 (OpenSSL 4.1 in the prebuilt wheels) and zstandard 0.26 (zstd 1.6); the compressed format stays compatible.
- Building cryptography from source needs Rust 1.85, which the package builders install.
- An uncompressed upload from 1 MiB is received directly into the bucket's file system and renamed into place, instead of being written twice.

### Removed

- `admin bucket delete --db-only`: deletion always removes everything the server holds for the bucket.
- The `ctime` form field of the file upload: the server never applied it. Clients that still send it keep working.

### Security

- A REST change may not carry the CID of a device another account has connected to the bucket (`409`): that device would not have been told of the change. Deletions, renames and symlinks also refuse a malformed CID (`400`).
- Symlink targets with `..` after a name are refused, and renames that would rebase a link outside the bucket are rejected (cross-bucket escape).
- `X-Forwarded-For` is honoured only from a peer listed in `HSYNC_TRUSTED_PROXIES`: a client can no longer choose its own address to dodge per-client limits and bans.
- A file uploaded as `<name>.backup` can no longer overwrite or stand in for the server's snapshot of `<name>`.
- An account can no longer map other tenants' bucket names through `POST /buckets` or the upload auto-create: refused names are budgeted (`HSYNC_RATE_LIMIT_BUCKET_PROBE`).
- Every `/api/v1/`, `/health` and `/metrics` answer carries `X-Content-Type-Options: nosniff` and a `default-src 'none'; frame-ancestors 'none'; sandbox` CSP, so a stored HTML or SVG file never renders in the server's origin.
- A connection must deliver each request line and its headers within 30 seconds: a client trickling them a byte at a time can no longer hold sockets open (slowloris).
- Delta signature batches, parsed whole in memory, take an in-flight slot (`HSYNC_MAX_IN_FLIGHT_BODIES`) like multipart bodies.

### Fixed

- `dev.env.example` / `prod.env.example` set `HSYNC_MIN_FREE_DISK_SPACE` with a unit, so the server starts with them.
- Deleting a bucket also deletes the versions the history store preserved for it.
- `HSYNC_RATE_LIMIT_DEFAULT` applies to every route without a limit of its own (`/health`, bucket info, creation and deletion, file deletion, members, owner, `/metrics`, the console assets); before, slowapi's middleware exempted them all.
- A write that fills the disk, a quota or the state database answers `507` `HSYNC-4004`, like the free-space guard, instead of `500`.
- A failed overwrite no longer leaves its `.backup.part.part` snapshot behind when the file was never replaced.
- `bench/bench_api.py` seeds its bucket again (it sent the directory inside the multipart filename, which the server refuses).
- `dev.env.example` and `prod.env.example` no longer set `HSYNC_TRUSTED_PROXIES` empty, which overrode the same-host proxy default.
- A rename accepts an uppercase `expected_sha256` instead of answering `409`.
- The periodic state database cleanup reclaims up to 1000 free pages per pass instead of one.
- An interrupted upload continues from the bytes already received; before, a lost connection discarded them. This applies to uncompressed uploads from 1 MiB.
- Web console settings: decimal sizes and units are kept as typed, changes marked *Applies at restart* wait for it, command-line options such as `--ssl` show as in effect, and values that would block every request, negative sizes and key validities over 36500 days are refused.
- `compile.sh`: with a prerelease version, the `deb-all` summary lists the packages it built, and the `deb-all` and `rpm-all` install commands name the right files.

## [1.2.0] - 2026-12-05

### Added

- `hsync-server admin maintenance prune-backups` reclaims the `<path>.backup`
  snapshots left by an interrupted publish. A snapshot whose file is missing is
  kept: the download endpoint serves it as the last complete copy.
- `bench/bench_api.py` measures per-endpoint REST latency plus the
  listing/download concurrency curve with the node's CPU% (the single-process
  ceiling); `bench/server_process.py` is the shared launcher it and `soak.py`
  now use.
- `HSYNC_EXPOSE_VERSION_HEADERS` (default `false`) opts in to the
  `X-Server-Version`/`X-Protocol-Version` response headers.
- `GET /api/v1/admin/buckets/{bucket}/history` and
  `POST /api/v1/admin/buckets/{bucket}/history/{entry_id}/restore` expose a
  bucket's preserved versions over the admin API, delegating the causal part to
  the same restore the CLI uses, for a deployment without a shell.
- The history store prunes itself: a daily sweep (with an immediate first pass)
  applies the retention window and the volume share, and a failed sweep is logged
  and retried instead of stopping the server.
- `HSYNC_HOST` sets the bind address (loopback by default) and
  `HSYNC_ALLOW_PLAINTEXT` opts in to cleartext HTTP/WS on a non-loopback bind.

### Changed

- The hash-cache identity follows the filesystem via
  `hsync_common.fs_identity.content_identity`.
- Upload arbitration orders concurrent uploads by the advertised corrected mtimes
  (a fixed one-second guard; content identity within it). The receiver's own clock
  trust never gates it: a host that cannot vouch for its clock already advertises
  `corrected_mtime = 0`, so the decision is a pure function of the replicated
  metadata and the server (which never measures a reference) still ranks the
  uploads chronologically (ADR-0054).
- `POST /delta/apply` requires `payload_size` in the metadata part (the literal
  payload's wire bytes): a missing or non-numeric value is a `400`, mirroring the
  P2P master. The field is the progress total the peer reports on.
- The file listing resolves each entry's bucket-relative path once and fetches
  the version store and its lock once per pass, instead of a registry lookup
  (with an `os.getpid` fork check) per entry.
- Responses no longer advertise the server build by default: the version headers
  are opt-in, uvicorn's `Server` header is suppressed, a `426` echoes only the
  caller's own protocol value, and 404/405 answer a generic `{"error": …}`
  envelope instead of the framework's `{"detail": …}` shape.
- A validation error (`422`) keeps its field-level `validation_errors` in the log
  only, so the response no longer maps the request schema to the caller.
- Enabling `HSYNC_ENABLE_DOCS` on a non-loopback bind logs a warning: the shipped
  Swagger UI and OpenAPI schema describe the whole API to whoever reaches them.
- The server binds `127.0.0.1` by default: serving the network is an explicit
  `HSYNC_HOST`/`--host` decision, and a cleartext bind on a routable interface is
  refused at startup unless `HSYNC_ALLOW_PLAINTEXT=true`.

### Fixed

- The startup hash preload (`set_sha256_hashes`) stats each file before hashing,
  so a file changed during the hash is no longer stored under a fresh identity
  with a stale digest.
- Upload, resume and overwrite files with names up to 255 UTF-8 bytes without exceeding the filesystem limit for temporary files.
- `DELETE …/files` prunes the directory the deletion emptied (and its emptied
  ancestors) instead of keeping it as an intentional empty folder, so a folder a
  peer deleted no longer comes back while its files stay deleted.
- The file listing no longer re-hashes the bucket at startup or past 10k files:
  it reads the preloaded SHA-256 cache through `register_sha256_cache_provider`,
  and the streamed JSON is batched, so a 1,073-file listing drops from ~471 ms
  to ~39 ms p50 (and the first listing after the preload from ~158 ms to ~5 ms
  on a 200x1 MiB bucket).
- An upload whose filename exceeds 255 bytes answers `400`/`HSYNC-1007` instead
  of failing with a `500`: the portable-name policy rejects it before the
  filesystem write (`ENAMETOOLONG`).
- A graceful shutdown releases the process-wide state DB handles
  (`close_shared_state`), so the final WAL checkpoint runs and no connection is
  left to the garbage collector; the admin subcommands, which never enter the
  lifespan, close through `atexit`.
- A bucket-creation race no longer removes the winner's directory, and a failed
  ownership insert withdraws only a still-empty directory.
- A rename is journaled in the bucket's state DB before the filesystem move: an
  interrupted move is settled at the next start (or on the next request to the
  bucket) instead of leaving a deletion marker on a live source or a destination
  without its version, and a refused move leaves the source and its deletion
  history untouched.
- `DELETE …/files` and the live `deleted` handler remove a dangling symlink
  instead of leaving it on disk, and the marker belongs to the link path: the
  target is never read, so its digest is never attached to the deletion.
- The upload that creates a bucket enforces `HSYNC_MAX_BUCKETS_PER_ACCOUNT`
  too: a first upload can no longer exceed the per-account cap (403, nothing
  created); the admin CLI and the admin create-on-behalf endpoint stay exempt.
- A `deleted` event shaped as a directory for a symlink now removes the link
  (a dir-symlink included) instead of failing the `rmtree` and leaving it on the
  hub; the target tree is never touched.

## [1.1.0] - 2026-11-11

### Changed

- Dependency refresh: `typer` 0.29.

### Fixed

- A resumable upload whose preflight offset no longer matches the server's
  `.part` (a duplicate writer appended bytes, or the partial was already
  renamed) answers `202` with the true offset and keeps the partial — the peer
  re-probes and resumes instead of failing permanently.
- Concurrent uploads to the same destination are serialized, so a duplicate
  trigger (watcher + full sync) can no longer corrupt the `.part` with two
  concurrent writers.

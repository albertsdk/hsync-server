# HSYNC Server — Decisions

Ecosystem ADRs live once under
[`../../hsync-common/docs/internal/adr/`](../../hsync-common/docs/internal/adr/README.md).
This page maps those that constrain the server to the code that honors them, plus
server-local choices too small for an ADR.

## ADRs that bind the server

| ADR | Server code |
| --- | --- |
| [0001 server-vs-p2p-modes](../../hsync-common/docs/internal/adr/0001-server-vs-p2p-modes.md) | the whole process is the REST/WS half; p2p is client-only |
| [0003 tombstone-gossip](../../hsync-common/docs/internal/adr/0003-tombstone-gossip.md) | `hsync_server/tombstones.py`, `hsync_server/api/files/list.py::get_tombstones`, `hsync_server/api/files/list.py::post_tombstones` |
| [0005 protocol-versioning](../../hsync-common/docs/internal/adr/0005-protocol-versioning.md) | `hsync_server/middleware.py::VersionMiddleware`, WS handshake in `hsync_server/api/events.py::ws_events` |
| [0022 causal-vector-clock-conflict-model](../../hsync-common/docs/internal/adr/0022-causal-vector-clock-conflict-model.md) | `hsync_server/versions.py`, `hsync_server/arbitration.py::arbitrate_upload` (shared by upload and delta apply, inside the `FileLockManager` section), `hsync_server/hashes.py` |
| [0023 corrected-mtime-tie-break](../../hsync-common/docs/internal/adr/0023-corrected-mtime-tie-break.md) | same arbitration; `incoming_corrected_mtime` compared with the stored value, SHA-256 fallback; exposed via `hsync_server/versions.py::server_version_info` |
| [0025 sqlite-external-state-store](../../hsync-common/docs/internal/adr/0025-sqlite-external-state-store.md) | `hsync_server/config.py::get_state_dir`; per-bucket DBs, no in-bucket marker |
| [0044 rename-propagates-as-a-move](../../hsync-common/docs/internal/adr/0044-rename-propagates-as-a-move.md) | `hsync_server/api/files/rename.py::rename_file`, `hsync_server/versions.py::move_version`, `hsync_server/tombstones.py::record_path_deletion` |
| [0068 server-release-check](../../hsync-common/docs/internal/adr/0068-server-release-check.md) | `hsync_server/update_check.py`, `hsync_server/api/admin_server.py::check_update`, console `webui/src/pages/UpdateSection.tsx`; lookup shared with the desktop in `hsync-common/hsync_common/releases.py` |

## Server-local decisions

- **Filesystem for user data, SQLite for causal metadata.** The SHA-256 cache stays in memory (rebuilt at startup).
- **Per-bucket WS pools** (`hsync_server/api/connection_manager.py::BucketConnectionManager`): isolation and smaller fan-out; global slot accounting still caps total and per-IP connections.
- **WS rename keeps two branches on purpose** (`hsync_server/api/events_handlers/handlers.py::_handle_dir_rename`, `::_handle_file_rename`): they share a short skeleton but differ in model, version operation and deletion markers; a generic helper would need untyped accessors for a few lines (semantic reuse over superficial similarity).
- **One serving process per state directory, enforced.** WS registry, version/tombstone mirrors and locks, the rename-journal retry set, the hash cache, per-file locks and rate-limit counters are in-process state, so a second process would act on stale copies. `hsync_server/main.py::lifespan` holds an exclusive `flock` (`hsync_server/instance_lock.py::acquire_instance_lock`) and `uvicorn.run` gets no `workers`; any second process fails with `ServerAlreadyRunningError`. The admin CLI runs alongside (SQLite serializes writes) except commands that drop a bucket's cached state: they take `hsync_server/instance_lock.py::exclusive_state_access` and refuse while a server serves.
- **Single event loop; blocking work offloaded.** I/O and GIL-releasing CPU work (hashing, decompression, delta signatures, account-store reads, fsync) run via `asyncio.to_thread`; compressed downloads use a dedicated CPU-sized pool held only while a batch compresses (`hsync_server/compression.py::async_compress_stream`). **Deliberately not offloaded**: state-DB writes (cheaper than the thread hop), arbitration/delete critical sections (atomicity), the upload's fused single-pass SHA-256, and the pre-upload backup snapshot (runs outside the per-path lock and must stay atomic against the loop).
- **Per-account tokens + bucket membership** (`hsync_server/auth.py`, `hsync_server/auth_store/`): `hs_<id>_<secret>`, SHA-256-hashed 256-bit secrets (a slow KDF adds nothing to a secret that long), per-request DB re-check; replaces the shared API key (ADR-0008).
- **Persisted self-signed service identity** (`hsync_server/ssl_utils.py::ensure_certificates`, ADR-0037): stable TLS fingerprint for client pinning across restarts; rotation via `admin tls rotate`.
- **Resumable uploads via `.part` + fsync** (`hsync_server/api/files/staged_upload.py::StagedUpload`) for flaky NAS links.
- **Download serves the primary; the `.backup.part.part` snapshot is a fallback only.** Every writer publishes through an atomic same-directory `replace`, so a download sees a complete file. Preferring the transient `<path>.backup.part.part` was a TOCTOU (the uploader removes it mid-request → 500). Refs: `hsync_server/api/files/upload.py::_backup_existing_file`, `hsync_server/api/files/download.py::download_file`.
- **External-surface hardening.**
  - Symlink confinement is decided per target *shape*: `..` after a name component is refused (an intermediate directory could be swapped for a link later); renames check the links they rebase.
  - Failed token verifications are budgeted per client network (valid tokens are never refused); pending WS handshakes hold their own slot pool; per-IP keys collapse IPv6 to `/64`.
  - Tenant isolation: optional per-account storage quota (403, not 507, because clients retry 5xx), history eviction from the largest bucket first, per-account delta token shares (refusal body, not 5xx, so the client falls back). Bucket names are global, so creation answers whether a name is taken: `409 bucket_exists` for a bucket the caller may use, `409 bucket_unavailable` for a foreign one, charged per account to `HSYNC_RATE_LIMIT_BUCKET_PROBE` (`hsync_server/rate_limiter.py::BucketProbeLimiter`); a spent budget answers 429 to every creation, POST and upload auto-create alike (`hsync_server/api/authz.py::ensure_bucket_access`), so free and taken names look the same.
  - `/metrics` is admin-only; admin tokens can be restricted to CIDR networks.
  - The global bucket namespace lets `POST /buckets` (409) reveal that a name exists. Accepted: names are not secrets, and a per-account namespace would change the contract.

## Distribution decisions

Refs: `.github/workflows/release.yml`, `.github/workflows/publish-pypi.yml`, `install.sh`, `run.sh`, `compile.sh`, `tests/test_compile_script.py`, `tests/test_install_script.py`.

- **Container image is the primary distribution**; a tag push builds a multi-arch GHCR image and publishes `install.sh`, `compose.yaml`, `SHA256SUMS`, native binaries, `.deb` and `.rpm` assets (same set as `hsync-rendezvous`). `install.sh` pins a resolved `vX.Y.Z` in `.env`, never the floating `:latest`, so `docker compose pull` never upgrades implicitly.
- **`install.sh` verifies the image signature before writing anything** (Sigstore/cosign keyless, identity limited to tag refs): a missing `cosign` or refused signature leaves no `.env`/`compose.yaml`. `--no-verify` opts out; `--image-digest` pins an exact image. Mirrors `hsync-rendezvous` decision 74.
- **`install.sh` prints prerequisite guidance, never executes it** ("never installs Docker / never runs sudo"); duplicated in `hsync-rendezvous/install.sh` because each ships as a standalone asset.
- **Fixed-name `latest` aliases** for release assets so docs link `releases/latest/download/<name>` (`RELEASES.md` §5.8).
- **PyPI** is a separate workflow: Trusted Publishing (OIDC, no stored token), clean-venv install check of the wheel (published metadata pins the released `hsync-common`), tag/version mismatch aborts.
- **Uniform `run.sh`** (clone-and-run) mirrors `hsync-rendezvous/run.sh`; the five install methods are one page each behind a link-only chooser (`docs/getting-started.md`).
- **Standalone/Debian/RPM builds** reuse the client/rendezvous packaging machinery; container builders pin inputs (digest-pinned qemu binfmt image, verified `rustup-init`, prebuilt `python` base image to avoid compiling CPython under qemu).
- **Container builds install the `build` group explicitly** (`poetry install --only main,build`): under Poetry 2.x `--with` is ignored inside `--only`, which silently installed no PyInstaller.

## House rules

- **Zero backward compatibility**: a protocol-version mismatch is a hard fail; no legacy endpoints.
- **SSOT reuse**: models, protocol, validation and permissions come from `hsync_common`; never forked here.
- A change to `HSYNC_*` flags/behaviors also updates `hsync-wd-os5` packaging and both `llm-wiki/` and `docs/` (see `AGENTS.md`).

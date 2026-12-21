# HSYNC Server — Decisions

Ecosystem-wide ADRs are recorded once under
[`../../hsync-common/docs/internal/adr/`](../../hsync-common/docs/internal/adr/README.md). This page
maps the ones that constrain the server to the server code that honors them, plus
the server-local choices not big enough for an ADR.

## ADRs that bind the server

| ADR | Server code that implements it |
| --- | ------------------------------ |
| [0001 server-vs-p2p-modes](../../hsync-common/docs/internal/adr/0001-server-vs-p2p-modes.md) | this whole process is the REST/WS server half; p2p is client-only |
| [0003 tombstone-gossip](../../hsync-common/docs/internal/adr/0003-tombstone-gossip.md) | `tombstones.py`; `GET/POST .../tombstones` (`hsync_server/api/files/list.py::get_tombstones`, `hsync_server/api/files/list.py::post_tombstones`) |
| [0005 protocol-versioning](../../hsync-common/docs/internal/adr/0005-protocol-versioning.md) | REST `VersionMiddleware` hard-fail 426 + malformed `X-Client-Name` 400 (`hsync_server/middleware.py::VersionMiddleware`); WS handshake mismatch (`api/events.py`) |
| [0022 causal-vector-clock-conflict-model](../../hsync-common/docs/internal/adr/0022-causal-vector-clock-conflict-model.md) | per-bucket version stores (`versions.py`) + causal upload arbitration (`arbitration.py`, shared by upload and delta-apply, `FileLockManager` critical section); SHA-256 dedup (`hashes.py`) + checksum verify on upload |
| [0023 corrected-mtime-tie-break](../../hsync-common/docs/internal/adr/0023-corrected-mtime-tie-break.md) | same arbitration core, now with the chronological tie-break: `arbitrate_upload` takes `incoming_corrected_mtime` (form field on upload and metadata on delta/apply), compares it with the stored `corrected_mtime`, falls back to SHA-256 when unknown/tied, records the winner via `record_version` and exposes it in listings (`server_version_info`) and the 201 `version` object |
| [0025 sqlite-external-state-store](../../hsync-common/docs/internal/adr/0025-sqlite-external-state-store.md) | `get_state_dir()`; `versions.py` / `tombstones.py` (per-bucket DB `server/<bucket>.db`, no in-bucket marker); `.hsyncnodeid` next to the state dir |
| [0044 rename-propagates-as-a-move](../../hsync-common/docs/internal/adr/0044-rename-propagates-as-a-move.md) | `PATCH .../files` (`hsync_server/api/files/rename.py::rename_file`): per-request tombstone for the source (`hsync_server/tombstones.py::record_path_deletion` / `hsync_server/tombstones.py::record_deletion_tree`), carried version (`hsync_server/versions.py::move_version` / `hsync_server/versions.py::move_version_prefix`), cleared destination markers, `renamed` broadcast ([rest-api.md](modules/rest-api.md)) |

## Server-local decisions

- **Filesystem for user data; SQLite for causal metadata.** Bucket files live
  under `get_buckets_path()`. Versions and tombstones live in per-bucket DBs
  `get_state_dir()/server/<bucket>.db` (ADR-0025). SHA-256 cache is still in-memory
  and rebuilt at startup (`hsync_server/main.py::_serve` → `hsync_server/hashes.py::set_sha256_hashes`).
- **Per-bucket WS pools** (`hsync_server/api/connection_manager.py::BucketConnectionManager`) instead of one global hub:
  isolation + smaller broadcast fan-out; global slot accounting still caps total
  and per-IP connections (`hsync_server/config.py::get_ws_max_connections` / `hsync_server/config.py::get_ws_max_connections_per_ip`).
- **WS rename keeps two branches on purpose.** `hsync_server/api/events_handlers/handlers.py::_handle_dir_rename` and `::_handle_file_rename` share a short skeleton (validate both sides, confine links, tolerate an already-applied descendant, best-effort bookkeeping), but differ in the model, the version operation (`move_version_prefix` vs `move_version`) and the deletion markers (tree vs single). A generic helper would need untyped accessors for a handful of lines, so the local symmetry is preferred (AGENTS.md: semantic reuse over superficial similarity).
- **One serving process per state directory, enforced.** The WS registry and
  presence counters (`hsync_server/api/connection_manager.py::BucketConnectionManager`), the per-bucket
  version/tombstone store mirrors and locks, the rename-journal retry set, the
  SHA-256 cache, the per-file `asyncio.Lock`s and the rate-limit counters are
  in-process state, so a second process on the same state directory would act on
  stale copies. `hsync_server/main.py::lifespan` holds an exclusive `flock`
  (`hsync_server/instance_lock.py::acquire_instance_lock`) for as long as it
  serves, and `uvicorn.run` gets no `workers` argument: any second serving
  process (another instance, `uvicorn --workers N`, a container on the same
  volume) fails at startup with `ServerAlreadyRunningError`. The admin CLI runs
  alongside the server (SQLite serializes its writes, and the server re-reads
  the rows it touches), except the commands that drop a bucket's cached sync
  state: they take the same lock (`hsync_server/instance_lock.py::exclusive_state_access`)
  and refuse while a server serves.
- **Single event loop; blocking work offloaded to threads.** Blocking I/O
  and GIL-releasing CPU work run via `asyncio.to_thread` (file hashing,
  decompression, delta signatures/match, the account-store reads and writes of
  token verification and account emission, fsync);
  compressed downloads use a dedicated CPU-sized pool (`hsync_server/compression.py::_COMPRESS_MAX_WORKERS`):
  `async_compress_stream` (`hsync_server/compression.py::async_compress_stream`) reads on the loop via
  `aiofiles` and offloads one ~1 MiB batch at a time, holding a worker only
  while a batch is compressed — never while the consumer is parked on socket
  backpressure — so a small pool serves many concurrent slow downloads without
  starvation. **Not offloaded**: state-DB writes (`record_version` /
  `record_deletion`, p50 ~21 us in `bench/bench_versions.py` — cheaper than the
  `to_thread` hop) and the delete/upload arbitration critical sections
  (atomicity). The upload's fused SHA-256 stays on the loop: it is a deliberate
  single-pass optimisation and hashlib releases the GIL on large buffers; the
  pre-upload backup snapshot is deliberately synchronous because it runs
  *outside* the per-path lock and must stay atomic against the loop.
- **Per-account tokens + bucket membership** (`auth.py` → `auth_store/`) —
  `hs_<id>_<secret>` tokens with roles (`admin`/`client`) and per-bucket
  `owner`/`member` membership; SHA-256-hashed 256-bit secrets (a slow KDF adds
  nothing to a secret that long), per-request DB re-check. Replaces the single shared API key (ADR-0008).
- **Persisted self-signed service identity** (`ssl_utils.py`, ADR-0037): ECDSA
  P-256, an unencrypted `0600` key in a `0700` directory, 20-year validity, so
  the TLS fingerprint is stable for client pinning across restarts; rotation via
  `admin tls rotate`, with an expiry warning at startup.
- **Resumable uploads via `.part` + fsync** (`api/files/upload.py`) for reliability
  on flaky NAS links.
- **Tag-driven GHCR release** (`.github/workflows/release.yml`): pushing a
  `vX.Y.Z` tag builds and pushes a multi-arch (`linux/amd64`, `linux/arm64`)
  image to `ghcr.io/albertsdk/hsync-server`,   tagged with the version and
  `latest`, then publishes the version-stamped `install.sh`, `compose.yaml`,
  `SHA256SUMS`, the Linux native binaries (`linux-amd64`/`linux-arm64`) and the
  `.deb` packages (`amd64`/`arm64`/`armhf`) and `.rpm` packages
  (`x86_64`/`aarch64`) as GitHub release assets — the same asset set as
  `hsync-rendezvous`. Build context is the repo root with
  `../hsync-common` checked out alongside, matching `docker.sh`/`Dockerfile`.
  `install.sh` generates local secrets and deploys that pinned image; the
  container image remains the primary distribution (a standalone executable is
  also available — see below).
- **PyPI package** (`.github/workflows/publish-pypi.yml`): a workflow separate
  from the image/asset pipeline runs `poetry build`, verifies in a clean
  virtualenv that the wheel installs from PyPI and answers
  `hsync-server --version` (the published metadata pins the released
  `hsync-common==X`; the `[tool.poetry.dependencies]` path override never
  reaches it), then publishes with Trusted Publishing (OIDC,
  `environment: pypi`, no stored token). `workflow_dispatch` offers a
  `testpypi` dry run, and a tag/version mismatch aborts before building. The
  container stays the primary distribution; PyPI serves Python hosts.
- **Fixed-name `latest` aliases**: the `release` job copies each versioned asset
  to a stable name (`hsync-server-linux-amd64.tar.gz`, `hsync-server-amd64.deb`,
  `hsync-server-x86_64.rpm`, …) so the docs link
  `releases/latest/download/<name>` without a version (`RELEASES.md` §5.8);
  guarded by `tests/test_compile_script.py`.
- **`install.sh --version latest`**: the installer resolves the latest stable
  GitHub Release by following the `github.com/<repo>/releases/latest` redirect
  with `curl -fsSIL -w %{url_effective}` (no GitHub API, no rate limit; drafts
  and pre-releases are excluded by GitHub), then pins the **resolved** `vX.Y.Z`
  tag in `.env` — the floating GHCR `:latest` tag is deliberately not written
  to `.env`, so a plain `docker compose pull` never upgrades implicitly
  (`install.sh`, `resolve_latest_version`).
- **`install.sh` verifies the image signature before writing anything**: the
  release `image` job signs the pushed digest keyless with Sigstore/cosign
  (`id-token: write`, `cosign-installer`, `cosign sign --yes …@<digest>`) and
  `install.sh` runs `cosign verify` against the release workflow's OIDC identity
  (`--certificate-identity-regexp` limited to `refs/tags/…`, because the server
  signs on tag pushes only) as a **preflight**, before `umask`/`install_files`:
  a missing `cosign` or a refused signature therefore leaves no
  `.env`/`compose.yaml` behind. `--no-verify` opts out explicitly and
  `--image-digest sha256:<hex>` pins an exact image (`image_reference`,
  persisted as `HSYNC_IMAGE` on install **and** on re-run). A failure prints
  cosign's own diagnostics and, when `cosign_major_version` < 3, names the
  upgrade — current releases use the v3 bundle format that a v2 binary cannot
  read. Mirrors `hsync-rendezvous` decision 74.
- **Uniform `run.sh` (clone-and-run)**: a thin wrapper (`run.sh`) that checks the
  sibling `../hsync-common`, creates the in-project `.venv` via Poetry (main
  group only) and execs `hsync-server` — the mirror of `hsync-rendezvous/run.sh`.
  The five installation methods are one page per method
  (`docs/getting-started-<script|docker|deb|rpm|source>.md`) behind a link-only
  chooser (`docs/getting-started.md`), kept identical in shape to the rendezvous.
- **Standalone binary build** (`compile.sh`, targets `native`/`rpi`): a PyInstaller
  onefile freeze mirroring the client/rendezvous build scripts. `native` uses the
  host virtualenv's Poetry `build` group; `rpi` cross-builds armhf/arm64 in
  Docker from `packaging/rpi/Dockerfile.builder` (Python 3.14.9, Poetry, and the
  Rust toolchain needed for the armhf `cryptography` source build) under
  `qemu-user` binfmt. The frozen binary speaks the same CLI/protocol as
  `python -m hsync_server`; the container image stays the primary distribution.
- **Debian and RPM packaging** (`compile.sh`, targets `deb`/`deb-all` and
  `rpm`/`rpm-all`): a `--onedir` PyInstaller freeze staged as a `.deb`/`.rpm`,
  reusing the packaging machinery of hsync-client/hsync-rendezvous
  (`packaging/deb/`, `_semver_to_debian`, `_finalize_deb_stage`,
  `_inject_shlib_depends` via `dpkg-shlibdeps`; `packaging/rpm/` reuses the same
  payload plus `_semver_to_rpm`/`_arch_to_rpm`). The
  package installs under `/usr/lib/hsync-server` (with `/usr/bin/hsync-server`),
  `hsync-server.service`, a `/etc/hsync-server/hsync-server.conf` conffile and a
  dedicated `_hsync-server` user; the unit is registered but not enabled, and
  `HSYNC_ADMIN_KEY` is left for the operator to set. `deb-all` cross-builds
  amd64/arm64/armhf and `rpm-all` cross-builds x86_64/aarch64 inside Docker;
  both are built and published by the release workflow.
  The cross-build image pins its build inputs: the privileged `qemu-user-static`
  binfmt image is pulled by digest and Rust is installed from a SHA256-verified,
  version-pinned `rustup-init` rather than piping a remote script to a shell.
  The builder base is the official multi-arch `python:3.14.9-bookworm` image
  (prebuilt CPython), so the arm64 build no longer compiles CPython under
  qemu-user (where host qemu-aarch64 7.2.0 segfaults).
- **Container builds install the `build` group explicitly** (`rpi`/`deb-all`):
  `poetry install --only main,build`. Under Poetry 2.x (2.3.2, pinned in the
  builder image) a co-present `--with` is ignored inside `--only`, so the
  previous `--only main --with build` silently installed no PyInstaller (exit
  code 0, `pyinstaller` absent on PATH) and the cross-build targets aborted;
  guarded by `tests/test_compile_script.py`.
- **Download serves the primary; `.backup` is a fallback only.** Every writer
  publishes through an atomic same-directory `replace`, so a download already
  observes a complete file (the previous inode until the publish, the new one
  after) and returns the complete previous version while an upload is in flight.
  The transient `<path>.backup` snapshot (`hsync_server/api/files/upload.py::_backup_existing_file`)
  is therefore used only when the primary is absent. Preferring it was a TOCTOU:
  the uploader removes the backup once its publish completes, so a reader that
  selected it could hit `FileNotFoundError` in the stat, the checksum
  (`compute_sha256_async`) or `FileResponse` — a 500 on a benign concurrent
  overwrite (`hsync_server/api/files/download.py::download_file`). The checksum read now also
  maps a vanished file to the same 404 the stat produces.
- **`install.sh` prints prerequisite guidance instead of a bare failure.**
  Missing prerequisites keep the existing final error lines
  (`required command not found: docker`, `Docker Compose v2 is required`) but
  first print per-distro install commands and the canonical Docker docs URLs
  (family from `/etc/os-release`, OS from `uname`); the daemon check
  (`docker info`, bounded by `timeout`/`gtimeout`) runs only when starting, so
  `--no-start` stays client-side, and other missing tools (`openssl`/`tar`/
  `curl`) get a one-line hint. Guidance is printed, never executed, so the
  "never installs Docker / never runs sudo" contract holds; it is duplicated in
  `hsync-rendezvous/install.sh` because each `install.sh` ships as a standalone
  release asset (`tests/test_install_script.py` covers it).
- **External-surface hardening (2026-12).**
  - Symlink confinement is decided per target *shape*, not only by the target's
    current resolution: `..` after a name component is refused, because a check
    passed now can be escaped later by swapping an intermediate directory for a
    link. Renames check the links they rebase (`links_stay_confined`).
  - Failed token verifications are budgeted per client network
    (`HSYNC_RATE_LIMIT_AUTH`); once spent, further failures get 429 / close
    1013, while valid tokens keep passing. Pending WS handshakes hold their own
    slot pool.
  - Per-IP keys collapse IPv6 to its `/64`.
  - Tenant isolation of shared resources: an optional per-account storage quota
    (403, not 507, because the client retries 5xx); history eviction from the
    largest bucket first; per-account delta token shares (a refusal body, not a
    5xx, so the client falls back instead of retrying).
  - `/metrics` is admin-only. Admin tokens can be restricted to CIDR networks.
  - The global bucket-name namespace still lets `POST /buckets` (409) reveal that
    a name exists. This is accepted: names are not secrets, and making the
    namespace per-account would change the contract.

## House rules (from `AGENTS.md`)

- **Zero backward compatibility**: a protocol-version mismatch is a hard fail, not
  a negotiation. No legacy endpoints.
- **SSOT reuse**: models, protocol, validation, permissions come from
  `hsync_common`; the server never forks them.
- Changes to `HSYNC_*` flags / behaviors require the synchronized WD My Cloud OS5
  packaging update (see `AGENTS.md` domain-critical rules) and a docs update in
  both `llm-wiki/` and `docs/`.

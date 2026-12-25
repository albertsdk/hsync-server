# HSYNC Server — Testing Guide

This guide covers the test suite for the HSYNC Server: structure, how to run
tests, how to write new tests, and cross-project testing with `hsync-common`.

> For development setup, see [CONTRIBUTING.md](../../CONTRIBUTING.md).

## Table of Contents

- [Running tests](#running-tests)
- [Test structure](#test-structure)
- [Fixtures](#fixtures)
- [Writing new tests](#writing-new-tests)
- [Contract testing (OpenAPI)](#contract-testing-openapi)
- [Performance testing](#performance-testing)
- [Cross-project testing](#cross-project-testing)

---

## Running tests

```bash
# Install dev dependencies (already set up via committed virtualenv)
# If needed: poetry install

# Run the full suite
.venv/bin/python -m pytest

# Run a specific file
.venv/bin/python -m pytest tests/test_api_files_crud.py

# Run with verbose output
.venv/bin/python -m pytest -v

# Run with coverage
.venv/bin/python -m pytest --cov=hsync_server --cov-report=term-missing

# Run only tests matching a pattern
.venv/bin/python -m pytest -k "upload"

# Run only integration tests
.venv/bin/python -m pytest -m integration

# Run unit tests only (exclude integration)
.venv/bin/python -m pytest -m "not integration"

# Stop on first failure
.venv/bin/python -m pytest -x
```

## Test structure

```
tests/
├── __init__.py                             # Package marker
├── conftest.py                             # Shared fixtures and test configuration
├── history_helpers.py                      # Shared helpers for the preserved-versions tests
├── test_admin_history_api.py               # Admin REST surface of the preserved-versions store
├── test_api_files_advanced.py              # File operations: advanced scenarios
├── test_api_files_crud.py                  # File CRUD: upload, download, list, delete
├── test_api_files_permissions.py           # Integration: metadata-only permission endpoints
├── test_api_files_rename.py                # Integration: rename/move endpoint
├── test_api_files_validation.py            # File operations: input validation
├── test_api_integration.py                 # End-to-end integration tests
├── test_api_utils.py                       # API utility helpers
├── test_arbitration_corrected_mtime.py     # Unit: ADR-0023 corrected-mtime tie-break in upload arbitration
├── test_bb_admin_client_lifecycle.py       # Black-box: admin account lifecycle (rotate/disable/enable/expiry, cascade delete)
├── test_bb_admin_history.py                # Black-box: preserved versions per bucket (list + restore)
├── test_bb_auth_protocol_limits.py         # Black-box: auth, protocol version and rate-limit use cases
├── test_bb_bucket_lifecycle.py             # Black-box: bucket create/read/list/delete lifecycle, isolation, presence, restart persistence
├── test_bb_client_interop.py               # Black-box: real hsync-client CLI driven from the server repo (TLS interop)
├── test_bb_delta_transfer.py               # Black-box: delta transfer use case (signatures, tokens, apply)
├── test_bb_download_compression.py         # Black-box: download-side zstd compression for large files
├── test_bb_file_download_delete.py         # Black-box: file download (incl. HTTP Range resume) and delete use cases
├── test_bb_file_rename.py                  # Black-box: move/rename endpoint (no re-upload, deletion marker, guards)
├── test_bb_file_upload.py                  # Black-box: file upload use case (resume, compression, overwrite, disk-space 507, decompression-bomb guard)
├── test_bb_maintenance_prune_conflicts.py  # Black-box: `admin maintenance prune-conflicts` CLI
├── test_bb_members_presence.py             # Black-box: bucket membership (grant/list/revoke) and presence counters
├── test_bb_metrics_auth.py                 # Black-box: monitoring endpoint auth and Prometheus exposition
├── test_bb_security.py                     # Black-box security probes (opt-in: HSYNC_BB_SECURITY=1)
├── test_bb_server_concurrency.py           # Black-box: parallel REST + WebSocket concurrency stress
├── test_bb_symlinks.py                     # Black-box: structural symlink replication (create, list, download, delete, refusals)
├── test_bb_tombstones_status.py            # Black-box: tombstone listing, merge, and resumable upload-status
├── test_bb_websocket_relay.py              # Black-box: WebSocket event-relay (handshake, fan-out, echo suppression)
├── test_bench_compare.py                   # Benchmark comparison regression decisions
├── test_bucket_provisioning.py             # Bucket provisioning ownership
├── test_builtin_admin.py                   # Built-in admin token delivery
├── test_compile_script.py                  # Container build commands in `compile.sh`
├── test_compression.py                     # Zstandard compression unit tests
├── test_concurrency_hardening.py           # Concurrency regressions in shared server state
├── test_config.py                          # Configuration loading and validation
├── test_conflict_rejection.py              # Shared conflict-rejection plan (upload + delta apply)
├── test_connection_manager.py              # WebSocket connection pool management
├── test_coverage_gaps.py                   # Coverage gap fillers
├── test_delta_endpoints.py                 # Delta transfer REST endpoints
├── test_docker_script.py                   # docker.sh script behavior
├── test_error_handlers.py                  # Global exception handler tests
├── test_event_handlers.py                  # WebSocket event business logic
├── test_file_lock_manager.py               # Per-path lock manager: serialization and bounded registry
├── test_file_utils.py                      # File system operations and safety checks
├── test_hashes.py                          # SHA-256 computation and cache
├── test_health.py                          # Health check endpoint tests
├── test_history.py                         # Preserved-versions store: capture, listing, retention
├── test_history_maintenance.py             # Preserved-versions retention sweep
├── test_install_script.py                  # install.sh script tests
├── test_logger.py                          # Logging configuration
├── test_main.py                            # Application lifecycle and startup
├── test_maintenance.py                     # Opt-in conflicted-copy maintenance sweep
├── test_memory_bounds.py                   # Memory bounds under load
├── test_middleware.py                      # Middleware chain behavior
├── test_models.py                          # Data model validation
├── test_models_sync_action.py              # SyncAction model tests
├── test_openapi_contract.py                # OpenAPI schema contract tests
├── test_presence.py                        # Bucket presence counters and `GET /presence`
├── test_rate_limiter.py                    # Per-endpoint rate limiting
├── test_routers.py                         # Router wiring and auth dependencies
├── test_security.py                        # Authentication and security tests
├── test_ssl_utils.py                       # Certificate generation and SSL context
├── test_state_layout.py                    # Per-bucket sync-state DB layout (ADR-0025)
├── test_state_maintenance.py               # State-DB maintenance (ADR-0025)
├── test_store_registry_concurrency.py      # Per-bucket store registry: memoization + lock under threads
├── test_token_bucket.py                    # Token bucket algorithm unit tests
├── test_stream_sessions.py                 # Early-transfer sessions: open, blocks, commit, limits
├── test_tree_delete_window.py              # A recursive delete is authoritative for its subtree
├── test_upload_backup.py                   # Overwrite backup helper (hard link, copy fallback)
├── test_versions.py                        # SQLite version store (ADR-0025)
├── test_websocket.py                       # WebSocket endpoint and event flow
└── ws_helpers.py                           # WebSocket client helpers shared by the relay tests
```

## Fixtures

`conftest.py` provides shared fixtures used across the test suite:

| Fixture | Scope | Purpose |
|---------|-------|---------|
| `isolated_server_state` (autouse) | function | Isolated temp `state/` and `buckets/` dirs (monkeypatched per module), cache resets, admin rendezvous |
| `no_tests_touch_real_repo_state` (autouse) | function | Fails any test that mutates the repository's real `state/server/` DBs or creates/removes dirs under the real `buckets/` |
| `deterministic_cli_output` (autouse) | function | Forced plain, uncolored CLI output (CI-safe assertions) |
| `_prevent_os_environ_leakage` (autouse) | function | Removes env vars added by a test on teardown |
| `_scrub_hsync_env` (autouse) | function | Removes every `HSYNC_*` inherited from the developer's shell (except `HSYNC_ADMIN_KEY`) so `Settings()` defaults are hermetic |
| `client` / `client_no_auth` | function | Async HTTPX clients against a fresh FastAPI test app, with/without admin auth |
| `test_app` | function | Assembled router/handler stack on isolated state (no uvicorn) |
| `live_server` / `start_live_server` / `restartable_live_server` / `bb_http` / `bb_bucket` | module/function | Black-box harness: real server subprocess on an ephemeral port with scrubbed `HSYNC_*` env and temp dirs; `restartable_live_server` restarts on shared buckets/state so persistence can be exercised |

### Using fixtures

All file paths inside a test go through `get_buckets_path()` / `get_state_dir()`,
which the `isolated_server_state` fixture has already pointed at the test's temp dirs:

```python
import os
from pathlib import Path

import pytest

from hsync_server.config import get_buckets_path


@pytest.mark.asyncio
async def test_upload_file(client):
    """Upload a file and verify it's stored correctly."""
    os.makedirs(Path(get_buckets_path()) / "test-bucket", exist_ok=True)
    response = await client.post(
        "/api/v1/buckets/test-bucket/files",
        files={"file": ("hello.txt", b"Hello, World!", "text/plain")},
    )
    assert response.status_code == 201
    stored = Path(get_buckets_path()) / "test-bucket" / "hello.txt"
    assert stored.read_text() == "Hello, World!"
```

## Test isolation — never touch the repository's real state

The server's settings default to the repository layout (absolute, resolved
`<repo>/buckets` and `<repo>/state`, `config.py:_HSYNC_PATH`), so a test that
forgets to isolate its state would silently pollute the developer's real
`state/server/` and `buckets/` with test rows and directories, leaving
`bb-*` "ghost" test buckets behind in `admin bucket list`.
The suite enforces isolation at **three independent levels**:

1. **`isolated_server_state` (autouse)** — every in-process test runs against temporary
   `state/` and `buckets/` dirs: `get_state_dir` and `get_buckets_path` are
   monkeypatched in every module that binds them at import time (the list in
   `conftest.py` is the single place to extend when a new module imports those
   helpers), followed by cache resets and admin rendezvous.
2. **Black-box harness** — the live server runs as a **subprocess** whose
   environment is scrubbed of every `HSYNC_*` variable and re-pointed to
   `tempfile.mkdtemp` directories (`conftest.py:_start_live_server`).
3. **`no_tests_touch_real_repo_state` (autouse safety net)** — before and after
   each test it takes a read-only logical snapshot of the repository's real
   `state/server/` DBs (tables `clients`, `bucket_members`, `buckets`,
   `folders`, `versions`, `tombstones`; opened with `mode=ro`, so the snapshot
   itself can never create `-wal`/`-shm` side files) and of the real `buckets/`
   directory set. Any difference fails the **offending test** with an
   explanatory message — leftovers become a red test instead of silent
   pollution.

Configuration is isolated separately by **`_scrub_hsync_env` (autouse)**: every
in-process test runs with the developer's `HSYNC_*` variables removed (only
`HSYNC_ADMIN_KEY` survives — the conftest sets it at import time for the
built-in admin), so `Settings()` default-value assertions are hermetic and
independent of the execution environment; `monkeypatch.delenv` restores them on
teardown. This mirrors the same fixture in `hsync-client`'s conftest. Note it
covers per-test reads only: the rate limiter captures `HSYNC_RATE_LIMIT_*` at
module import time (`rate_limiter.py:55`), which a per-test scrub cannot undo.

> If a run ever leaves test rows behind anyway (for example from an older run),
> clean them up with
> `hsync-server admin bucket delete --bucket <name>`, which also deletes a
> ghost bucket whose directory no longer exists.

## Writing new tests

### File operation tests

For tests involving file uploads, downloads, or deletions:

1. Use `test_client` for HTTP requests
2. Use `temp_bucket` for isolated filesystem state
3. Include `auth_headers` to satisfy the API key requirement
4. Verify both the HTTP response and the filesystem state

### WebSocket tests

WebSocket tests use FastAPI's `TestClient.websocket_connect()`:

```python
def test_websocket_event_broadcast(test_client, auth_headers):
    with test_client.websocket_connect("/api/v1/buckets/test-bucket/events/test-cid") as ws:
        # Send auth message first
        ws.send_json({"type": "auth", "api_key": "test-key"})
        response = ws.receive_json()
        assert response["type"] == "auth_ok"
```

### Error case tests

For every endpoint, test at least these error scenarios:

- Missing authentication (401)
- Invalid API key (401)
- Rate limit exceeded (429)
- Invalid input (422)
- Resource not found (404)
- Path traversal attempts (400 or 422)

### Rate limiter tests

Rate limiter tests need to simulate multiple rapid requests:

```python
def test_rate_limit_enforced(test_client):
    for _ in range(501):  # Default is 500/minute
        test_client.get("/health")
    response = test_client.get("/health")
    assert response.status_code == 429
```

## Contract testing (OpenAPI)

`test_openapi_contract.py` validates the generated OpenAPI schema against
expectations. It ensures:

- All endpoints are documented with correct HTTP methods
- Request and response schemas match the implementation
- Authentication requirements are correctly specified
- New endpoints are not accidentally exposed without auth

When adding a new endpoint:

1. Add the endpoint to the router
2. Run `poetry run python scripts/export_openapi.py` to regenerate the schema
3. Update contract test expectations
4. Update `docs/api.md` with the new endpoint documentation

## Performance testing

The `bench/` directory holds the performance suite: L1 in-process
micro-benchmarks of the per-request wrappers (chained by `bench/run_all.py`,
which writes the committed `bench_result.txt` baseline; `bench/compare.py`
flags A/B regressions), a startup benchmark (`bench/bench_startup.py`), a
compression-path benchmark (`bench/bench_compression.py`) and the
long-running L3 soak (`bench/soak.py`). They are plain scripts: never
collected by pytest, never run in CI. See `bench/README.md` for scope,
isolation rules and run commands. The test suite stays on correctness and
contract validation.

## Black‑box tests (`test_bb_*.py`)

The `test_bb_*.py` files are **behavioural, use‑case‑driven** tests that
drive the **real** server over loopback HTTP and WebSocket. No internal
logic is mocked — only the filesystem (temp buckets directory) and the
API key are test fixtures.

**These tests are disabled by default** (opt‑in via ``HSYNC_BB_SERVER=1``),
because they spin up a live server subprocess and require more resources
than unit tests.

| File | What it covers |
|------|---------------|
| `test_bb_admin_client_lifecycle.py` | Admin account lifecycle: create, rotate the key, disable/enable, clear the expiry, refuse deleting an owner without `cascade=true`, and remove its buckets with it. |
| `test_bb_admin_history.py` | Preserved versions of a bucket: an overwrite and a delete are listed on the admin route and one version is restored through it. |
| `test_bb_auth_protocol_limits.py` | Authentication, protocol‑version mismatch, rate‑limit enforcement, auth negatives on protected routes, and the empty `/health` payload served without credentials. |
| `test_bb_bucket_lifecycle.py` | Bucket create / read / list / delete lifecycle, cross‑bucket isolation, presence, and state persistence across a server restart. |
| `test_bb_client_interop.py` | Real hsync‑client CLI driven from the server repo over TLS (capabilities, upload, two‑client convergence). |
| `test_bb_delta_transfer.py` | Delta transfer use case (signatures, tokens, apply, negatives). |
| `test_bb_download_compression.py` | Download-side compression contract: large files stream zstd (`Content-Encoding: zstd`), below-threshold files are never re-encoded by the gzip layer, metadata responses stay gzipped, and parallel compressed downloads round-trip. |
| `test_bb_file_download_delete.py` | File download (including the HTTP Range 206/416 resume contract) and delete use cases. |
| `test_bb_file_rename.py` | Move/rename endpoint: the destination appears without a payload, the vacated path keeps a deletion marker, and the guards answer as specified (404 missing source, 409 occupied destination / checksum mismatch, 400 unsafe or symlink source). |
| `test_bb_file_upload.py` | File upload use case (resume, compression, overwrite, validation, disk‑space 507, decompression‑bomb guard). |
| `test_bb_members_presence.py` | Bucket membership (grant/list/revoke) and presence counters with a connected member. |
| `test_bb_metrics_auth.py` | Monitoring endpoint: the exposition is refused without a token, and the authenticated document is Prometheus text that never leaks the bearer. |
| `test_bb_server_concurrency.py` | Parallel REST load (upload/list/download/delete from several clients) and WebSocket relay fan-out from concurrent publishers. WS helpers shared via `tests/ws_helpers.py`. |
| `test_bb_symlinks.py` | Structural symlink replication: `POST /symlinks` creates the link, the listing carries `(path, target)`, download serves the target, delete removes only the link, and the refusals hold (escaping target/path, empty target, non-empty directory, move of a link). |
| `test_bb_tombstones_status.py` | Tombstone listing, causal merge, and resumable upload‑status. |
| `test_bb_websocket_relay.py` | WebSocket event‑relay (handshake, fan‑out, echo suppression, rejection). |
| `test_bb_security.py` | **Opt‑in** (`HSYNC_BB_SECURITY=1`): adversarial security probes — auth bypass, path traversal/confinement, upload integrity/DoS, delta‑token binding, info disclosure, WebSocket abuse. Shared probes in `pentest/probes.py`; report in `pentest/SECURITY_FINDINGS.md`. |

The concurrency module is deliberately bounded (6 threads, 8 KiB payloads) so it
fits the CI budget; the long-running load/RSS measurement is `bench/soak.py`.

To opt in:
```bash
HSYNC_BB_SERVER=1 .venv/bin/python -m pytest tests/test_bb_*.py
```

### Security probes (`test_bb_security.py`)

`test_bb_security.py` is an **adversarial** black‑box suite (penetration‑style
probes over the public HTTP/WS surface). Because it sends deliberately hostile
traffic, it is gated **in addition** by `HSYNC_BB_SECURITY=1` (mirrors
`hsync-rendezvous`'s `HSYNC_BB_SECURITY=1` opt‑in) and stays out of the default
black‑box run. The probes are shared with the standalone runner
(`pentest/run_pentest.py`) and documented in `pentest/SECURITY_FINDINGS.md`.

```bash
HSYNC_BB_SERVER=1 HSYNC_BB_SECURITY=1 \
  .venv/bin/python -m pytest tests/test_bb_security.py -v
```

Scale knob: `HSYNC_BB_SERVER_SECURITY_QUOTA_BUCKETS` (default 5) — buckets
created in the no‑quota probe.

## Concurrency tests

Shared state is hammered under real parallelism by:

- `test_concurrency_hardening.py` — signature cache, delta token store and
  SHA-256 cache races (see the module docstring for the invariants);
- `test_store_registry_concurrency.py` — `PerKeyStores` memoization and the
  per-bucket lock under 12 threads, plus concurrent `record_version` /
  `record_deletion`: every row must survive in the state DB;
- `test_bb_server_concurrency.py` — parallel clients over the public REST and
  WebSocket surfaces (see the BB table above);
- `test_compression.py::TestConcurrentStreamedCompression` — concurrent
  `async_compress_stream` calls must own independent compressors;
- `test_concurrency_hardening.py::TestDeltaLiteralCompressionHardening` —
  concurrent delta-literal compression must round-trip every payload.

## Cross-project testing

The server depends on `hsync-common` models. When changing models in
`hsync-common`, always run both test suites:

```bash
# From hsync-common
cd ../hsync-common && .venv/bin/python -m pytest

# From hsync-server
cd ../hsync-server && .venv/bin/python -m pytest
```

Model changes that break the server are caught by the server's model tests
(`test_models.py`, `test_models_sync_action.py`) and contract tests.

## See also

- [CONTRIBUTING.md](../../CONTRIBUTING.md) — development setup and workflow.
- [Developer Guide](developer.md) — internal implementation details.
- [API Reference](../api.md) — endpoint documentation for writing API tests.
- [Architecture](architecture.md) — system overview and request lifecycle.

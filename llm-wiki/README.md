# HSYNC Server — LLM Wiki (Index)

A map of `hsync-server`, the single FastAPI process that stores bucket data,
serves the REST file API and relays real-time sync events over WebSocket. It
builds on `hsync-common` (models, wire protocol, utilities).

**What this wiki is for.** Where things live, how the pieces interact, the
invariants the code relies on, and *why*. It does not mirror the code: defaults,
env vars, endpoint lists and step-by-step flow are read from the referenced
symbols and from the generated OpenAPI snapshot. When the wiki and the code
disagree, the code wins: fix the page.

**References.** A file path, `::` and the symbol, for example
`hsync_server/main.py::app` (a method is written `Class.method`), relative to
this repository root; cross-repo references start with the sibling repository
(`hsync-common/hsync_common/…`). They are code spans, not links.
`python3 ../hsync-common/scripts/dev/check_doc_links.py .` fails on any reference
or relative link that no longer resolves.

## Map

| Page | Read it when working on | Code |
| --- | --- | --- |
| [architecture.md](architecture.md) | anything: bootstrap, middleware order, routers, layering, storage, packaging | `hsync_server/main.py`, `hsync_server/middleware.py`, `hsync_server/routers.py`, `compile.sh` |
| [modules/rest-api.md](modules/rest-api.md) | REST endpoints: buckets, upload/download, delta, rename, delete, listings, members | `hsync_server/api/` |
| [modules/websocket.md](modules/websocket.md) | WS handshake, event handlers, connection registry, path safety | `hsync_server/api/events.py`, `hsync_server/api/events_handlers/`, `hsync_server/api/connection_manager.py` |
| [modules/infrastructure.md](modules/infrastructure.md) | config, auth, rate limits, TLS, hash cache, compression, errors, quota, history, maintenance | `hsync_server/*.py`, `hsync_server/auth_store/` |
| [modules/webui.md](modules/webui.md) | the web admin console SPA: API client, session, i18n, CSP constraints | `webui/` |
| [data-models.md](data-models.md) | server-local state, on-disk layout, accounts/membership, tombstones, history | `hsync_server/tombstones.py`, `hsync_server/versions.py`, `hsync_server/history.py`, `hsync_server/auth_store/` |
| [decisions.md](decisions.md) | before changing something that looks odd: ADR → code map and server-local rules | — |
| [modules/benchmarks.md](modules/benchmarks.md) | only when measuring performance (bench suite and findings) | `bench/` |

Human guides (diagrams, API, sync flow, operations) live in
[`../docs/`](../docs/README.md) and [`../docs/internal/`](../docs/internal/architecture.md);
the wiki links to them instead of repeating them.

## Quick facts

- Package root `hsync_server/`; ASGI object `hsync_server/main.py::app`;
  CLI `hsync_server/__main__.py::main`.
- Version, `HEADER_*` names and the `X-Client-Name` validator are re-exported from
  `hsync-common/hsync_common/constants.py`; the API prefix is
  `hsync-common/hsync_common/protocol/rest.py::REST_API_PREFIX`.
- Auth: per-account tokens verified through `hsync_server/auth.py::verify_api_key`
  against `hsync_server/auth_store/`; roles plus bucket membership gate access.
- Persistence: files under `hsync_server/config.py::get_buckets_path`; causal
  state in per-bucket SQLite DBs under `hsync_server/config.py::get_state_dir`
  (ADR-0025); the SHA-256 cache is in memory.
- Exposure is fail-closed: loopback bind by default, cleartext on a routable
  interface refused without `HSYNC_ALLOW_PLAINTEXT` (`hsync_server/__main__.py::main`).
- One serving process per state directory, enforced by
  `hsync_server/instance_lock.py::acquire_instance_lock`.
- Distribution (image, `.deb`, `.rpm`, native binaries, PyPI): see
  [architecture.md](architecture.md) and [decisions.md](decisions.md).

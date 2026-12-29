# HSYNC Server — Architecture

Single FastAPI process: REST for file transfer and bucket management, WebSocket
for event fan-out. Bucket **bytes** are directories on disk; causal versions,
tombstones and accounts live in SQLite (one DB per bucket plus a global auth DB,
ADR-0025). Diagrams: `../docs/internal/architecture.md`.

## Map

| Component | Entry points | Role |
| --- | --- | --- |
| App assembly | `hsync_server/main.py::app`, `hsync_server/main.py::lifespan`, `hsync_server/main.py::_serve` | middleware, routers, metrics; lifespan takes the instance lock, then bootstraps admin, preloads the hash cache, starts maintenance tasks |
| CLI / process | `hsync_server/__main__.py::main`, `hsync_server/__main__.py::run`, `hsync_server/cli/registry.py::app` | serve command + `admin` groups; frozen app exposes the same CLI |
| Routers | `hsync_server/routers.py::auth_router`, `hsync_server/api/admin.py::admin_router`, `hsync_server/routers.py::public_router` | account token / admin role / no auth (health, time, WS) |
| Web admin console | `hsync_server/api/admin_session.py::session_router`, `hsync_server/webui.py::webui_router` | session login/info/logout and the SPA assets (ADR-0067); included only with `HSYNC_WEBUI_ENABLED` |
| Endpoints | `hsync_server/api/` | attach to a router by decorator in their own module; `main.py` only imports and includes |
| Auth | `hsync_server/auth.py::verify_api_key`, `hsync_server/auth.py::verify_session`, `hsync_server/api/authz.py::check_bucket_access` | token or console-session verify + membership gate |
| Errors | `hsync_server/error_handlers.py::register_exception_handlers` | `HSyncError` → HTTP code via `EXCEPTION_STATUS_CODES`, uniform envelope |
| Broadcast | `hsync_server/api/connection_manager.py::bucket_manager` | REST writes and WS handlers fan events out to bucket subscribers |

## Middleware order (outermost → innermost)

Added in `hsync_server/main.py::app`; the last added runs first.

1. `VersionMiddleware` (`hsync_server/middleware.py::VersionMiddleware`) — hard-fail 426 on REST protocol mismatch (body echoes only the caller's own value), 400 on a malformed `X-Client-Name`; version headers only with `HSYNC_EXPOSE_VERSION_HEADERS`.
2. `RequestIdMiddleware` (`hsync_server/middleware.py::RequestIdMiddleware`) — tracing id.
3. `ActivityMiddleware` (`hsync_server/activity.py::ActivityMiddleware`) — counts answered sync API requests (and 5xx) for the console's activity samples; outside the 413/401 layers so refusals count too.
4. `ApiSecurityHeadersMiddleware` (`hsync_server/middleware.py::ApiSecurityHeadersMiddleware`) — `nosniff` and a `default-src 'none'; frame-ancestors 'none'; sandbox` CSP on every `/api/v1/`, `/health` and `/metrics` answer, so a stored HTML/SVG file never renders in the server's origin; the console and `/docs` keep their own policy.
5. `AdminNoStoreMiddleware` (`hsync_server/middleware.py::AdminNoStoreMiddleware`) — `Cache-Control: no-store` on every admin API answer, refusals included (tokens, CSRF token, configuration).
6. `AdminAuditMiddleware` (`hsync_server/audit.py::AdminAuditMiddleware`) — records audited requests after their answer, from the identity the auth dependencies leave in `scope["state"]`; outside the 413/401 layers so refusals are recorded too.
7. CORS (`hsync_server/main.py::configure_cors`) — only with an explicit origin list; never wildcard + credentials.
8. `MaxRequestSizeMiddleware` — 413 at the ASGI boundary, before parsing and before auth.
9. `TransferAwareGZipMiddleware` — gzip at zlib level 6 (Starlette defaults to 9: ~1.7x the loop CPU for ~0.4% less on a listing), **except** transfer payload paths (download, delta data) whose coding is the sync protocol's own (identity | zstd) and must arrive byte-identical.
10. `DefaultRateLimitMiddleware` (`hsync_server/middleware.py::DefaultRateLimitMiddleware`) — applies `HSYNC_RATE_LIMIT_DEFAULT` to every route without a `@limiter.limit` of its own. It replaces slowapi's `SlowAPIMiddleware`, which finds no endpoint on FastAPI's included-router wrappers and so exempted every undecorated route; it resolves the endpoint from the routers' own routes (cached per method and path) and refuses with the app's 429 handler.

Every middleware above except CORS and gzip is pure ASGI: `BaseHTTPMiddleware` costs a task group and memory streams per request.

`PreAuthBodyMiddleware` (auth before a transfer body is read) is described in
[modules/infrastructure.md](modules/infrastructure.md). `/metrics` is
admin-only (`hsync_server/metrics.py::metrics_endpoint`).

## Layering

```
config / constants / exceptions / logger            (leaf)
hashes / compression / ssl_utils / rate_limiter
auth_store / auth / error_handlers / middleware / routers
api/  (buckets, files/*, events + events_handlers/*, admin, members, authz, health)
main.py  (assembles app, lifespan, middleware, routers, metrics)
```

Higher layers import lower ones. `api/*` reuses `hsync_common.models` and
`hsync_common.protocol.*`; the server never redefines wire types.

## Invariants & gotchas

- **Admin bootstrap token never reaches a captured log**: without `HSYNC_ADMIN_KEY` the generated token goes to stderr only on a TTY, else to a `0600` file in the state dir (`hsync_server/auth_store/accounts.py::AccountsMixin.bootstrap_admin`).
- **Lifespan order**: the instance lock comes first, so a second serving process fails before touching state (`hsync_server/instance_lock.py::acquire_instance_lock`).
- **Storage model**: empty dirs are kept by a sentinel file (`hsync_server/api/file_utils.py::ensure_sentinel_in_dir`); partial uploads use the `.hsync-part` suffix; deletions leave tombstones; no marker is written into served buckets. Layout in [data-models.md](data-models.md).
- A REST write updates disk and hash cache, records/clears tombstones, then broadcasts to WS subscribers (see [modules/rest-api.md](modules/rest-api.md), [modules/websocket.md](modules/websocket.md)).
- **Frozen builds** read `SYSTEM_CONFIG_FILE` themselves. Storage roots default to the repository root only in a source checkout, otherwise to the CWD (a PyInstaller bundle is read-only, a wheel lands in `site-packages`) (`hsync_server/__main__.py::_load_system_env_file`, `hsync_server/config.py::_default_storage_root`); `main` rejects a missing buckets root before uvicorn starts.
- **Admin CLI as root** switches to the owner of the data directories after loading the conffile, so the files it creates stay readable by the packaged daemon (`hsync_server/cli/privileges.py::drop_root_privileges`).

## Build & packaging

`compile.sh` (option surface shared by every HSYNC repo, see `agents/build.md`)
freezes the server with PyInstaller. Targets are listed by `compile.sh --help`:
`native`, `rpi` (onefile), `deb`/`deb-all`, `rpm`/`rpm-all` (onedir payload,
staged from `packaging/deb/` and `packaging/rpm/`).

- The web admin console is built on the host before every target (`build_webui` in `compile.sh`, Node.js required) and embedded as package data (`--collect-data hsync_server`: `hsync_server/webui_dist/` is the package's only non-Python data, so keep it that way or narrow the flag). The container builds read the same output from the mounted tree; the `Dockerfile` builds it in its own `node` stage; the wheel ships it through the pyproject `include`, built by `.github/workflows/publish-pypi.yml` before `poetry build`.
- Onefile and onedir flag sets are `_onefile_pyi_flags` / `_onedir_pyi_flags` in `compile.sh`; hidden imports for `hsync_server`/`hsync_common` submodules and uvicorn/websockets dynamic imports are pinned there.
- Packages install under `/usr/lib/hsync-server`, run as a dedicated `_hsync-server` user, grant the unit `CAP_NET_BIND_SERVICE`, register but do not enable the unit; an RPM erase keeps data and user.
- Cross-build targets (`deb-all`, `rpm-all`, `rpi`) need Docker with `qemu-user-static`; builder images pin their inputs (digest-pinned binfmt image, verified `rustup-init`).
- Releases (image, packages, binaries) are built by `.github/workflows/release.yml`; PyPI by `.github/workflows/publish-pypi.yml`. Credentials and permissions: `../CONTRIBUTING.md`.

## See also

[decisions.md](decisions.md), `../docs/internal/architecture.md`.

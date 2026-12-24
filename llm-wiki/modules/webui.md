# HSYNC Server — Web admin console (`webui/`)

The SPA served under `/admin/` (ADR-0067). Server side: `hsync_server/webui.py::webui_router`
serves the bundle, `hsync_server/api/admin_session.py::session_router` the
session; see [infrastructure.md](infrastructure.md). Developer commands and
rules: [`webui/README.md`](../../webui/README.md).

The `::symbol` anchor check covers Python only, so this page links TypeScript
files instead of naming their symbols.

## Map

| Concern | Where | Notes |
| --- | --- | --- |
| Entry, providers | [`main.tsx`](../../webui/src/main.tsx), [`App.tsx`](../../webui/src/App.tsx) | `BrowserRouter` basename `/admin`; the session gate renders the login page or the layout routes |
| API client | [`api/client.ts`](../../webui/src/api/client.ts) | openapi-fetch over the generated [`schema.d.ts`](../../webui/src/api/schema.d.ts); middleware adds the CSRF header to unsafe methods and reports a 401 (except on the session path) as a lost session |
| Queries, mutations | [`api/queries.ts`](../../webui/src/api/queries.ts) | TanStack Query; every mutation invalidates its list, the overview and the audit trail (previews included); disabling or deleting an account also its connections, and a cascade drops the cached history |
| Session | [`auth/session.tsx`](../../webui/src/auth/session.tsx), [`auth/presence.ts`](../../webui/src/auth/presence.ts) | CSRF token in memory only; recovered by `GET` on the session path at load. Presence is the last operator input in any console tab (shared through `localStorage`): after a minute without it the client marks requests `X-HSYNC-Background: 1`, and after the session's `idle_timeout_seconds` the page logs out by itself; input on a page that sends nothing pings the session every 5 minutes |
| i18n | [`i18n/`](../../webui/src/i18n/) | The platform's eleven languages (as `hsync-desktop`). `en.ts` is the key source and defines `Dictionary`; a counted message gives one form per CLDR category in `PLURAL_CATEGORIES` (ru/pl: one/few/many, zh/ja: other), picked by `Intl.PluralRules`; `i18n.test.ts` checks keys, placeholders and categories for every language. Backticked parts render as code through `RichText`; byte units come from `Intl` (`Go`, `ГБ`). "Bucket" stays the CLI's term (transliterated in ru/zh/ja), unlike the desktop's "share" |
| Pages | [`pages/`](../../webui/src/pages/) | dashboard alerts derive client-side from overview, accounts, buckets and config, and claim "nothing needs attention" only once all four loaded; a bucket page reads its owner and members from the inventory (ghosts included) and offers only deletion for a ghost |
| Errors | [`lib/errors.ts`](../../webui/src/lib/errors.ts) | `errorText` translates a refusal by `details.reason`, then by error code, then by status; the server's English message is the last resort |
| Key expiry | [`components/ExpiryField.tsx`](../../webui/src/components/ExpiryField.tsx) | keep / never / after N days / on a day (end of that local day, after today); create, rotate and set-expiry share it. "Keep" (the current instant, to the second) is offered only while the expiry lies ahead and is where rotate and set-expiry start; a passed expiry starts on an empty day, so neither dialog lifts it by default |
| Navigation | [`components/nav.ts`](../../webui/src/components/nav.ts), [`components/CommandPalette.tsx`](../../webui/src/components/CommandPalette.tsx) | one page list feeds the sidebar and the Ctrl/Cmd+K palette; the palette is a WAI-ARIA combobox over a listbox, mounted only while open (account and bucket lists load then), and links an account as `/accounts?q=<name>` |
| UI kit | [`components/ui/`](../../webui/src/components/ui/) | Tailwind only; native `<dialog>` for modals. A modal makes the page inert, so toasts portal into the topmost open dialog (`useToastHost`); `dismissible={false}` keeps a one-time secret from closing on Escape |
| Tests | [`test/harness.tsx`](../../webui/src/test/harness.tsx), [`test/setup.ts`](../../webui/src/test/setup.ts) | the whole app against a routed fetch double; setup installs the double before any module and polyfills `<dialog>` for jsdom |
| End-to-end | [`e2e/`](../../webui/e2e/), [`playwright.config.ts`](../../webui/playwright.config.ts) | Playwright drives the built bundle against a real server started by [`e2e/serve.mjs`](../../webui/e2e/serve.mjs); the only place the `Secure` cookie on loopback and the CSP are exercised in a browser |

## Invariants

- **Types are generated, not written.** `schema.d.ts` comes from the OpenAPI
  snapshot (`hsync-common/hsync_common/protocol/rest/openapi.json`), so admin
  endpoints must declare `response_model`: the server builds those bodies from
  `hsync_server/api/admin_models.py` (and `hsync_server/api/admin_server.py`'s
  own models). `npm run check:api` catches a stale `schema.d.ts`.
- **CSP without `unsafe-inline`** (`hsync_server/webui.py::SECURITY_HEADERS`):
  no injected `<style>`/`<script>`, which rules out CSS-in-JS and most headless
  dialog/toast libraries. The theme is applied from the module script
  ([`lib/theme.ts`](../../webui/src/lib/theme.ts)), not an inline script.
- **The token is never stored**: the login form clears it whatever the outcome.
- **The login form takes the bare `HSYNC_ADMIN_KEY`**
  ([`pages/LoginPage.tsx::toToken`](../../webui/src/pages/LoginPage.tsx)): 64 hex
  characters (or a pasted `HSYNC_ADMIN_KEY=` line) become
  `hs_HsyncAdminBuiltinId01_<key>`, mirroring
  `hsync_server/auth_store/credentials.py::BUILTIN_ADMIN_ID` (in
  [`lib/accounts.ts`](../../webui/src/lib/accounts.ts), which also keeps the
  built-in admin's delete and role actions disabled). Outside a secure
  context it warns that the `Secure` cookie will be dropped.
- **Settings are one route per section** (`/settings/:section`, `/settings`
  redirects to the first); `components/nav.ts::SETTINGS_SECTIONS` mirrors
  `hsync_server/settings_overrides.py::GROUPS` and also feeds the command
  palette. The filter and "only changed" search every section. Labels and help
  are console i18n keys `setting.<HSYNC_NAME>` and `setting.<HSYNC_NAME>.help`
  (`pages/SettingsPage.tsx::settingText`); a setting without them shows its
  variable and the server's English description.
- **The sidebar is pinned to the viewport** on wide screens
  (`components/Layout.tsx::Layout`), so preferences and logout stay in view.
- **Settings drafts live in the query cache** (`pages/SettingsPage.tsx::useDraft`,
  key `DRAFT_KEY` in [`lib/settingsDraft.ts`](../../webui/src/lib/settingsDraft.ts)):
  they survive navigation and are dropped on sign-out with the rest of the
  cache. Because they outlive the page, the `beforeunload` guard lives in the
  layout (`useUnsavedSettingsGuard`), not on the settings page. An edit equal to the saved value is removed, and a
  setting that becomes locked drops its edit. Groups and kinds come from the
  server (`hsync_server/api/admin_server.py::config_view`); a byte size is
  edited as an amount and a binary unit and sent as an integer; a number that
  does not parse is sent as typed so the server's message explains it.
- **Refusals outside the console networks are a page, not JSON**
  (`hsync_server/webui.py::_refuse_outside_console_networks`): it names the
  caller's address, a network to list in `HSYNC_ADMIN_ALLOWED_NETWORKS` and the
  SSH tunnel, with the same security headers as the console.
- **Maintenance previews are bound to their criteria**: editing a field drops
  the preview, so the delete (`dry_run: false`) runs with the criteria the
  operator saw; it selects again, so its count may grow by what aged
  meanwhile. The server endpoints default to a dry run as well.
- Path constants the client cannot import from Python (`CSRF_HEADER`,
  `BACKGROUND_HEADER`, `SESSION_PATH`) mirror
  `hsync-common/hsync_common/protocol/rest.py::HEADER_ADMIN_CSRF`,
  `::HEADER_ADMIN_BACKGROUND` and `::REST_ADMIN_SESSION_PATH`; the generated path types catch a renamed route.
- Vite writes to `hsync_server/webui_dist/` (git-ignored, packaged through the
  poetry `include`); `hsync_server/webui.py::webui_available` turns its absence
  into a 404 and a startup warning.

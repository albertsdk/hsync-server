# HSYNC Server — web admin console sources

The single-page application the server serves under `/admin/` (ADR-0067):
React, TypeScript, Vite, Tailwind CSS and TanStack Query. Operators read
[`../docs/web-console.md`](../docs/web-console.md); this page is for changing
the console.

## Commands

Run from this directory, with Node.js 26 or later.

| Command | What it does |
| --- | --- |
| `npm ci` | Install the locked dependencies |
| `npm run dev` | Dev server on `http://localhost:5173/admin/`, proxying `/api` to a server on `127.0.0.1:9753` |
| `npm run build` | Type-check, then write the bundle to `../hsync_server/webui_dist/` |
| `npm test` | Unit and component tests (Vitest, jsdom) |
| `npm run typecheck` | TypeScript only |
| `npm run gen:api` | Regenerate `src/api/schema.d.ts` from the OpenAPI snapshot in `hsync-common` |
| `npm run check:api` | Fail when `src/api/schema.d.ts` no longer matches the snapshot |

The dev server needs a running `hsync-server` on loopback. The session cookie is
`Secure`, which browsers accept on `http://localhost`.

## Rules

- **Types come from the API.** Every request goes through the typed client in
  `src/api/client.ts`, whose types are generated from
  `hsync-common/hsync_common/protocol/rest/openapi.json`. After the snapshot
  changes, run `npm run gen:api` and commit the result; never edit
  `schema.d.ts` by hand.
- **The CSP has no `unsafe-inline`.** Nothing may inject `<script>` or `<style>`
  elements or `style` attributes in markup: style with Tailwind classes, and use
  libraries that do the same. Modals use the native `<dialog>` element.
- **The admin token never persists.** It is sent once to the session endpoint;
  the CSRF token lives in memory only and is recovered from `GET` on the
  session endpoint after a reload.
- **Every string is translated.** Add a key to `src/i18n/en.ts` and the same key,
  with the same `{placeholders}`, to every other dictionary: the tests fail
  otherwise.
- The build output and `node_modules/` are not committed.

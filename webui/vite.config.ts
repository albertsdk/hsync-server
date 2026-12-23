// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The server serves the build under WEBUI_PATH_PREFIX (hsync_common.protocol.rest)
// from hsync_server/webui_dist, which ships inside the Python package.
export default defineConfig({
  base: "/admin/",
  plugins: [react(), tailwindcss()],
  build: {
    outDir: "../hsync_server/webui_dist",
    emptyOutDir: true,
    // The CSP allows no inline script, so nothing may be inlined as a data: URL
    // module either.
    assetsInlineLimit: 0,
    sourcemap: false,
  },
  server: {
    // `npm run dev` proxies the API to a local server started with TLS off on
    // loopback (`hsync-server --host 127.0.0.1`).
    proxy: { "/api": "http://127.0.0.1:9753" },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["src/test/setup.ts"],
    // e2e/ holds the Playwright specs, run by `npm run test:e2e`.
    include: ["src/**/*.test.{ts,tsx}"],
  },
});

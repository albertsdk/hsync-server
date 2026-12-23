// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { defineConfig, devices } from "@playwright/test";

import { E2E_PORT } from "./e2e/constants.mjs";

// End-to-end tests drive the built console against a real server, in a real
// browser: the session cookie, the CSP and the routing are the server's own.
export default defineConfig({
  testDir: "e2e",
  // One server, shared state: the specs run in order.
  workers: 1,
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  reporter: process.env.CI ? "github" : "list",
  use: {
    baseURL: `http://127.0.0.1:${E2E_PORT}`,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: "node e2e/serve.mjs",
    url: `http://127.0.0.1:${E2E_PORT}/health`,
    reuseExistingServer: false,
    // SIGTERM, not the default kill: e2e/serve.mjs removes its data directory.
    gracefulShutdown: { signal: "SIGTERM", timeout: 10_000 },
    timeout: 60_000,
  },
});

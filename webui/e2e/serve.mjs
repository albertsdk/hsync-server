// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

// Start a real hsync-server for the end-to-end tests: plain HTTP on loopback,
// fresh buckets and state in a temporary directory removed on exit, and the
// built-in admin created from E2E_ADMIN_KEY. It serves the console from
// ../hsync_server/webui_dist, so build the console first.

import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { E2E_ADMIN_KEY, E2E_PORT } from "./constants.mjs";

const project = fileURLToPath(new URL("../..", import.meta.url));
const python = process.env.HSYNC_E2E_PYTHON ?? join(project, ".venv/bin/python");
const scratch = mkdtempSync(join(tmpdir(), "hsync-e2e-"));
for (const dir of ["buckets", "state", "certs"]) mkdirSync(join(scratch, dir));

const server = spawn(python, ["-m", "hsync_server", "--host", "127.0.0.1", "--port", String(E2E_PORT)], {
  cwd: scratch,
  stdio: "inherit",
  env: {
    ...process.env,
    HSYNC_BUCKETS: join(scratch, "buckets"),
    HSYNC_STATE_DIR: join(scratch, "state"),
    HSYNC_SSL_CERT_DIR: join(scratch, "certs"),
    HSYNC_ADMIN_KEY: E2E_ADMIN_KEY,
    HSYNC_LOG_LEVEL: "warning",
  },
});

const cleanUp = () => rmSync(scratch, { recursive: true, force: true });
server.on("exit", (code, signal) => {
  cleanUp();
  process.exit(code ?? (signal ? 0 : 1));
});
for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => server.kill("SIGTERM"));

// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

// Fail when src/api/schema.d.ts no longer matches the OpenAPI snapshot in
// hsync-common: run `npm run gen:api` after the snapshot changes.

import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));
const snapshot = join(root, "../../hsync-common/hsync_common/protocol/rest/openapi.json");
const committed = join(root, "src/api/schema.d.ts");
const scratch = mkdtempSync(join(tmpdir(), "hsync-webui-api-"));
const fresh = join(scratch, "schema.d.ts");

try {
  execFileSync(
    join(root, "node_modules/.bin/openapi-typescript"),
    [snapshot, "--default-non-nullable", "false", "-o", fresh],
    { stdio: ["ignore", "ignore", "inherit"] },
  );
  if (readFileSync(fresh, "utf8") !== readFileSync(committed, "utf8")) {
    console.error("src/api/schema.d.ts is stale: run `npm run gen:api`.");
    process.exitCode = 1;
  } else {
    console.log("src/api/schema.d.ts matches the OpenAPI snapshot.");
  }
} finally {
  rmSync(scratch, { recursive: true, force: true });
}

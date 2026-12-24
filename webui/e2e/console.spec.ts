// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { expect, test, type Page } from "@playwright/test";

import { E2E_ADMIN_TOKEN } from "./constants.mjs";

/** Fail the test on a CSP violation or an uncaught error in the page. */
function watchForFaults(page: Page): string[] {
  const faults: string[] = [];
  page.on("pageerror", (error) => faults.push(`pageerror: ${error.message}`));
  page.on("console", (message) => {
    if (message.type() === "error" && /Content Security Policy|Refused to/i.test(message.text())) {
      faults.push(`console: ${message.text()}`);
    }
  });
  return faults;
}

async function signIn(page: Page) {
  await page.goto("/admin/");
  await page.getByLabel("Admin token").fill(E2E_ADMIN_TOKEN);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
}

test("a bad token is refused", async ({ page }) => {
  const faults = watchForFaults(page);
  await page.goto("/admin/");
  await page.getByLabel("Admin token").fill("hs_HsyncAdminBuiltinId01_" + "0".repeat(64));
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText("This token is not valid.")).toBeVisible();
  expect(faults).toEqual([]);
});

test("the session survives a reload over http://127.0.0.1 and ends at logout", async ({ page, context }) => {
  const faults = watchForFaults(page);
  await signIn(page);

  // The cookie is Secure and HttpOnly; the browser keeps it on loopback.
  const [cookie] = (await context.cookies()).filter((c) => c.name === "hsync_admin_session");
  expect(cookie).toMatchObject({ httpOnly: true, secure: true, sameSite: "Strict" });

  await page.reload();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();

  // A deep link is served by the SPA fallback and routed client-side.
  await page.goto("/admin/settings/security");
  await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Built-in admin key" })).toBeVisible();

  await page.getByRole("button", { name: "Log out" }).first().click();
  await expect(page.getByLabel("Admin token")).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Admin token")).toBeVisible();
  expect(faults).toEqual([]);
});

test("an operator creates an account and a bucket, then removes them", async ({ page }) => {
  const faults = watchForFaults(page);
  await signIn(page);

  // Account: the token is shown once.
  await page.getByRole("link", { name: "Accounts" }).click();
  await page.getByRole("button", { name: "New account" }).click();
  const create = page.getByRole("dialog", { name: "New account" });
  await create.getByLabel("Name").fill("laptop");
  await create.getByRole("button", { name: "Create" }).click();
  const reveal = page.getByRole("dialog");
  await expect(reveal.getByText(/^hs_[A-Za-z0-9]+_[0-9a-f]{64}$/)).toBeVisible();
  // Shown once: a stray Escape must not lose it.
  await page.keyboard.press("Escape");
  await expect(reveal).toBeVisible();
  await reveal.getByRole("button", { name: "I have saved it" }).click();
  await expect(page.getByRole("cell", { name: "laptop", exact: true })).toBeVisible();

  // A refusal shows above the open form, where it can be read and dismissed.
  await page.getByRole("button", { name: "New account" }).click();
  const again = page.getByRole("dialog", { name: "New account" });
  await again.getByLabel("Name").fill("laptop");
  await again.getByRole("button", { name: "Create" }).click();
  const refusal = again.getByRole("alert");
  await expect(refusal).toBeVisible();
  await page.screenshot({ path: test.info().outputPath("refusal.png") });
  await refusal.getByRole("button", { name: "Close" }).click();
  await expect(refusal).toHaveCount(0);
  await again.getByRole("button", { name: "Cancel" }).click();

  // Bucket owned by the new account.
  await page.getByRole("link", { name: "Buckets" }).click();
  await page.getByRole("button", { name: "New bucket" }).click();
  const bucket = page.getByRole("dialog", { name: "New bucket" });
  await bucket.getByLabel("Name").fill("photos");
  await bucket.getByLabel("Owner").selectOption({ label: "laptop" });
  await bucket.getByRole("button", { name: "Create" }).click();
  await expect(page.getByRole("heading", { name: "photos" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "laptop", exact: true })).toBeVisible();

  // The command palette finds it again from anywhere.
  await page.getByRole("link", { name: "Dashboard" }).click();
  await page.keyboard.press("ControlOrMeta+k");
  await page.getByRole("combobox", { name: "Go to" }).fill("phot");
  await expect(page.getByRole("option", { name: /photos/ })).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "photos" })).toBeVisible();

  // Delete it, typing its name.
  await page.getByRole("button", { name: "Delete bucket" }).click();
  const confirm = page.getByRole("dialog", { name: "Delete bucket photos?" });
  await confirm.getByRole("textbox").fill("photos");
  await confirm.getByRole("button", { name: "Delete bucket" }).click();
  await expect(page.getByRole("heading", { name: "Buckets" })).toBeVisible();
  await expect(page.getByRole("link", { name: "photos" })).toHaveCount(0);

  // The audit log names the console session.
  await page.getByRole("link", { name: "Audit log" }).click();
  await expect(page.getByText("DELETE /api/v1/buckets/photos")).toBeVisible();
  // The account created, then the refused duplicate: refusals are recorded too.
  await expect(page.getByText("POST /api/v1/admin/clients")).toHaveCount(2);
  expect(faults).toEqual([]);
});

test("an operator changes settings, live and at restart, then restores them", async ({ page }) => {
  const faults = watchForFaults(page);
  await signIn(page);
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  const sections = page.getByRole("navigation", { name: "Sections" });
  const delta = page.getByRole("switch", { name: "Delta transfers" });
  const format = page.getByLabel("Log format");

  await sections.getByRole("link", { name: "Transfers" }).click();
  await expect(delta).toBeChecked();
  await delta.click();

  // Set in the environment: shown, locked.
  await sections.getByRole("link", { name: "Logging" }).click();
  await expect(page.getByRole("heading", { name: "Log level" })).toBeVisible();
  await format.selectOption("json");
  await expect(page.getByText("2 unsaved changes")).toBeVisible();
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Settings saved. Some apply at the next restart.")).toBeVisible();
  await expect(page.getByText(/^Some changes apply at the next restart: Log format\./)).toBeVisible();

  // Stored on the server; the search reaches every section.
  await page.reload();
  await expect(format).toHaveValue("json");
  await page.getByRole("searchbox", { name: "Filter settings" }).fill("delta");
  await expect(delta).not.toBeChecked();

  await page.getByRole("searchbox", { name: "Filter settings" }).fill("");
  await page.getByLabel("Only changed").check();
  for (const label of ["Delta transfers", "Log format"]) {
    const row = page.locator("div.grid", { has: page.getByLabel(label, { exact: true }) }).last();
    await row.getByRole("button", { name: "Restore default" }).click();
  }
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Settings saved.", { exact: true })).toBeVisible();
  await page.getByLabel("Only changed").uncheck();
  await sections.getByRole("link", { name: "Transfers" }).click();
  await expect(delta).toBeChecked();
  await expect(page.getByText(/^Some changes apply at the next restart/)).toHaveCount(0);
  expect(faults).toEqual([]);
});

test("the activity charts draw an hour of samples and follow the pointer", async ({ page }, testInfo) => {
  const faults = watchForFaults(page);
  // An hour of plausible traffic: the server itself needs an hour to collect it.
  const end = Math.floor(Date.now() / 1000);
  const samples = Array.from({ length: 120 }, (_, i) => ({
    at: end - (119 - i) * 30,
    connections: 3 + Math.round(2 * Math.sin(i / 9)),
    requests: 40 + Math.round(30 * Math.abs(Math.sin(i / 7))) + (i > 80 && i < 86 ? 160 : 0),
    errors: i === 83 ? 2 : 0,
    free_bytes: (40 - i * 0.02) * 1024 ** 3,
  }));
  await page.route("**/api/v1/admin/activity", (route) =>
    route.fulfill({ json: { interval_seconds: 30, samples } }),
  );
  await signIn(page);
  const chart = page.getByRole("img", { name: "Sync requests / min" });
  await expect(chart).toBeVisible();
  const box = (await chart.boundingBox())!;
  await page.mouse.move(box.x + box.width * 0.7, box.y + box.height / 2);
  await expect(chart).toHaveAttribute("aria-label", /^Sync requests \/ min: \d+ · /);
  await page
    .getByRole("region", { name: "Last hour" })
    .screenshot({ path: testInfo.outputPath("activity.png") });

  // The dark theme follows the system preference by default.
  await page.emulateMedia({ colorScheme: "dark" });
  await page.reload();
  await expect(chart).toBeVisible();
  await page.mouse.move(box.x + box.width * 0.3, box.y + box.height / 2);
  await page
    .getByRole("region", { name: "Last hour" })
    .screenshot({ path: testInfo.outputPath("activity-dark.png") });
  expect(faults).toEqual([]);
});

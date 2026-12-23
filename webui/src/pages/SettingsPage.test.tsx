// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { Schemas } from "../api/client";
import { json } from "../test/fetch";
import { renderAt, sent, serve } from "../test/harness";
import { editOf, formatSetting, splitBytes, toPayload } from "./SettingsPage";

type Entry = Schemas["ConfigEntry"];

function entry(overrides: Partial<Entry> & Pick<Entry, "name">): Entry {
  return {
    group: "transfers",
    kind: "integer",
    choices: null,
    minimum: null,
    maximum: null,
    value: 64,
    default: 64,
    source: "default",
    fixed: false,
    editable: true,
    apply: "live",
    pending_restart: false,
    running_value: null,
    description: null,
    ...overrides,
  };
}

const DOWNLOADS = entry({ name: "HSYNC_MAX_CONCURRENT_DOWNLOADS", description: "Concurrent download streams" });
const UPLOAD = entry({
  name: "HSYNC_MAX_UPLOAD_SIZE",
  kind: "bytes",
  value: 10 * 1024 ** 3,
  default: 10 * 1024 ** 3,
  apply: "restart",
});
const DELTA = entry({ name: "HSYNC_DELTA_ENABLED", kind: "boolean", value: false, default: true, source: "console" });
const PORT = entry({ name: "HSYNC_PORT", group: "network", value: 9753, default: 9753, fixed: true, editable: false });
const LEVEL = entry({
  name: "HSYNC_LOG_LEVEL",
  group: "logging",
  kind: "choice",
  choices: ["debug", "info"],
  value: "info",
  default: "info",
  source: "environment",
  editable: false,
  apply: "restart",
});

function view(entries: Entry[]): Schemas["ConfigView"] {
  return { entries, restart_required: entries.some((e) => e.pending_restart) };
}

const PATCH = "PATCH /api/v1/admin/config";

describe("setting values", () => {
  it("formats values as an env-file would", () => {
    expect(formatSetting(null)).toBeNull();
    expect(formatSetting("")).toBeNull();
    expect(formatSetting("<redacted>")).toBe("<redacted>");
    expect(formatSetting(9753)).toBe("9753");
    expect(formatSetting(false)).toBe("false");
  });

  it("shows a size in the largest unit that divides it", () => {
    expect(splitBytes(10 * 1024 ** 3)).toEqual({ input: "10", factor: 1024 ** 3 });
    expect(splitBytes(1536)).toEqual({ input: "1536", factor: 1 });
    expect(splitBytes(0)).toEqual({ input: "0", factor: 1024 ** 2 });
  });

  it("sends numbers as numbers and anything else as typed", () => {
    expect(toPayload(UPLOAD, { input: "20", factor: 1024 ** 3 })).toBe(20 * 1024 ** 3);
    expect(toPayload(DOWNLOADS, { input: " 8 ", factor: 1 })).toBe(8);
    expect(toPayload(DOWNLOADS, { input: "eight", factor: 1 })).toBe("eight");
    expect(toPayload(DELTA, { input: true, factor: 1 })).toBe(true);
    expect(toPayload(DELTA, { reset: true })).toBeNull();
    expect(editOf(DELTA, false)).toEqual({ input: false, factor: 1 });
  });
});

describe("settings page", () => {
  it("groups the settings and says which ones the console cannot change", async () => {
    serve({ "GET /api/v1/admin/config": () => json(view([PORT, DOWNLOADS, LEVEL])) });
    renderAt("/settings");
    const network = await screen.findByRole("region", { name: "Network" });
    expect(within(network).getByRole("heading", { name: "HSYNC_PORT" })).toBeInTheDocument();
    expect(within(network).getByText("9753")).toBeInTheDocument();
    expect(within(network).getByText("Environment only")).toBeInTheDocument();
    expect(within(network).queryByRole("textbox")).not.toBeInTheDocument();
    const logging = screen.getByRole("region", { name: "Logging" });
    expect(within(logging).getByText("Set in the environment")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Sections" })).toBeInTheDocument();
  });

  it("saves the edits in one request and applies the answer", async () => {
    const saved = view([
      { ...DOWNLOADS, value: 8, source: "console" },
      { ...UPLOAD, value: 10 * 1024 ** 4, source: "console", pending_restart: true, running_value: UPLOAD.value },
    ]);
    serve({
      "GET /api/v1/admin/config": () => json(view([DOWNLOADS, UPLOAD])),
      [PATCH]: () => json(saved),
    });
    const user = userEvent.setup();
    renderAt("/settings");
    const downloads = await screen.findByLabelText("HSYNC_MAX_CONCURRENT_DOWNLOADS");
    await user.clear(downloads);
    await user.type(downloads, "8");
    await user.selectOptions(screen.getByRole("combobox", { name: "Unit" }), "TB");
    expect(screen.getByText("2 unsaved changes")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Settings saved. Some apply at the next restart.")).toBeInTheDocument();
    expect(await sent(PATCH)[0]!.clone().json()).toEqual({
      values: { HSYNC_MAX_CONCURRENT_DOWNLOADS: 8, HSYNC_MAX_UPLOAD_SIZE: 10 * 1024 ** 4 },
    });
    expect(screen.queryByText(/unsaved change/)).not.toBeInTheDocument();
    expect(screen.getAllByText("Changed")).toHaveLength(2);
    expect(screen.getByText("Restart pending")).toBeInTheDocument();
  });

  it("shows the server's message next to each refused setting and keeps the edits", async () => {
    serve({
      "GET /api/v1/admin/config": () => json(view([DOWNLOADS])),
      [PATCH]: () =>
        json(
          {
            error: "HSYNC-1000",
            message: "Some values are not valid",
            details: { fields: { HSYNC_MAX_CONCURRENT_DOWNLOADS: "Input should be greater than or equal to 0" } },
          },
          400,
        ),
    });
    const user = userEvent.setup();
    renderAt("/settings");
    const downloads = await screen.findByLabelText("HSYNC_MAX_CONCURRENT_DOWNLOADS");
    await user.clear(downloads);
    await user.type(downloads, "-1");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Input should be greater than or equal to 0")).toBeInTheDocument();
    expect(screen.getByText("Nothing was saved: correct the highlighted settings.")).toBeInTheDocument();
    expect(downloads).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText("1 unsaved change")).toBeInTheDocument();
  });

  it("restores a default, and an edit back to the current value is no edit", async () => {
    serve({ "GET /api/v1/admin/config": () => json(view([DELTA])), [PATCH]: () => json(view([DELTA])) });
    const user = userEvent.setup();
    renderAt("/settings");
    const toggle = await screen.findByRole("switch", { name: "HSYNC_DELTA_ENABLED" });
    await user.click(toggle);
    expect(screen.getByText("1 unsaved change")).toBeInTheDocument();
    await user.click(toggle);
    expect(screen.queryByText(/unsaved change/)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Restore default" }));
    expect(toggle).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await sent(PATCH)[0]!.clone().json()).toEqual({ values: { HSYNC_DELTA_ENABLED: null } });
  });

  it("names the settings that wait for a restart", async () => {
    serve({
      "GET /api/v1/admin/config": () =>
        json(view([{ ...UPLOAD, value: 20 * 1024 ** 3, source: "console", pending_restart: true, running_value: 10 * 1024 ** 3 }])),
    });
    renderAt("/settings");
    expect(await screen.findByText(/^Some changes apply at the next restart: HSYNC_MAX_UPLOAD_SIZE\./)).toBeInTheDocument();
    expect(screen.getByText("Restart pending")).toBeInTheDocument();
  });

  it("filters to the changed settings", async () => {
    serve({ "GET /api/v1/admin/config": () => json(view([DOWNLOADS, DELTA])) });
    const user = userEvent.setup();
    renderAt("/settings");
    expect(await screen.findByLabelText("HSYNC_MAX_CONCURRENT_DOWNLOADS")).toBeInTheDocument();
    await user.click(screen.getByLabelText("Only changed"));
    expect(screen.queryByLabelText("HSYNC_MAX_CONCURRENT_DOWNLOADS")).not.toBeInTheDocument();
    expect(screen.getByLabelText("HSYNC_DELTA_ENABLED")).toBeInTheDocument();
    await user.type(screen.getByRole("searchbox", { name: "Filter settings" }), "nothing-like-this");
    expect(screen.getByText("No setting matches.")).toBeInTheDocument();
  });
});

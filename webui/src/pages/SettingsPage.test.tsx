// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { Schemas } from "../api/client";
import { json } from "../test/fetch";
import { renderAt, sent, serve } from "../test/harness";
import { editOf, formatSetting, settingText, splitBytes, toPayload } from "./SettingsPage";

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

  it("labels a setting in the console's language, or by its variable when it has no text", () => {
    const t = (key: string) => `t:${key}`;
    expect(settingText(t as never, PORT)).toEqual({ label: "t:setting.HSYNC_PORT", help: "t:setting.HSYNC_PORT.help" });
    expect(settingText(t as never, { name: "HSYNC_NEW", description: "From the server" })).toEqual({
      label: "HSYNC_NEW",
      help: "From the server",
    });
  });
});

describe("settings page", () => {
  it("shows one section at a time, labels first, the variable below", async () => {
    serve({ "GET /api/v1/admin/config": () => json(view([PORT, DOWNLOADS, LEVEL])) });
    const user = userEvent.setup();
    renderAt("/settings");
    const network = await screen.findByRole("region", { name: "Network" });
    expect(within(network).getByRole("heading", { name: "Port" })).toBeInTheDocument();
    expect(within(network).getByText("HSYNC_PORT")).toBeInTheDocument();
    expect(within(network).getByText("Environment only")).toBeInTheDocument();
    expect(within(network).getByText("9753")).toBeInTheDocument();
    expect(within(network).queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Logging" })).not.toBeInTheDocument();

    const sections = screen.getByRole("navigation", { name: "Sections" });
    await user.click(within(sections).getByRole("link", { name: "Logging" }));
    const logging = await screen.findByRole("region", { name: "Logging" });
    expect(within(logging).getByRole("heading", { name: "Log level" })).toBeInTheDocument();
    expect(within(logging).getByText("Set in the environment")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Network" })).not.toBeInTheDocument();
  });

  it("tells a value set in the environment from a setting fixed to it", async () => {
    const buckets = entry({
      name: "HSYNC_BUCKETS",
      group: "storage",
      kind: "string",
      value: "/srv",
      default: "/data",
      source: "environment",
      fixed: true,
      editable: false,
      apply: "restart",
    });
    serve({ "GET /api/v1/admin/config": () => json(view([buckets])) });
    renderAt("/settings/storage");
    const storage = await screen.findByRole("region", { name: "Storage" });
    expect(within(storage).getByText("Set in the environment")).toBeInTheDocument();
    expect(within(storage).getByText("Environment only")).toBeInTheDocument();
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
    renderAt("/settings/transfers");
    const downloads = await screen.findByLabelText("Concurrent downloads");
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

  it("takes a decimal size whose first digits are the saved value", async () => {
    const one = { ...UPLOAD, value: 1024 ** 3, source: "console" as const };
    serve({ "GET /api/v1/admin/config": () => json(view([one])), [PATCH]: () => json(view([one])) });
    const user = userEvent.setup();
    renderAt("/settings/transfers");
    const size = await screen.findByLabelText("Largest file");
    await user.type(size, ".5");
    expect(size).toHaveValue("1.5");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await sent(PATCH)[0]!.clone().json()).toEqual({ values: { HSYNC_MAX_UPLOAD_SIZE: 1.5 * 1024 ** 3 } });
  });

  it("keeps the unit picked before the amount of an unlimited size", async () => {
    const quota = { ...UPLOAD, name: "HSYNC_MAX_STORAGE_PER_ACCOUNT", value: 0, default: 0 };
    serve({ "GET /api/v1/admin/config": () => json(view([quota])), [PATCH]: () => json(view([quota])) });
    const user = userEvent.setup();
    renderAt("/settings/transfers");
    const size = await screen.findByLabelText("Storage per account");
    const unit = screen.getByRole("combobox", { name: "Unit" });
    await user.selectOptions(unit, "GB");
    expect(unit).toHaveDisplayValue("GB");
    expect(screen.queryByText(/unsaved change/)).not.toBeInTheDocument();
    await user.clear(size);
    await user.type(size, "50");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await sent(PATCH)[0]!.clone().json()).toEqual({
      values: { HSYNC_MAX_STORAGE_PER_ACCOUNT: 50 * 1024 ** 3 },
    });
  });

  it("keeps an edit made while a save is under way", async () => {
    let answer: (response: Response) => void = () => undefined;
    serve({
      "GET /api/v1/admin/config": () => json(view([DOWNLOADS, DELTA])),
      [PATCH]: () => new Promise<Response>((resolve) => (answer = resolve)),
    });
    const user = userEvent.setup();
    renderAt("/settings/transfers");
    await user.click(await screen.findByRole("switch", { name: "Delta transfers" }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    const downloads = screen.getByLabelText("Concurrent downloads");
    await user.clear(downloads);
    await user.type(downloads, "8");
    answer(json(view([DOWNLOADS, { ...DELTA, value: true }])));
    expect(await screen.findByText("Settings saved.")).toBeInTheDocument();
    expect(screen.getByText("1 unsaved change")).toBeInTheDocument();
    expect(downloads).toHaveValue(8);
  });

  it("keeps unsaved edits across sections", async () => {
    serve({ "GET /api/v1/admin/config": () => json(view([PORT, DOWNLOADS])) });
    const user = userEvent.setup();
    renderAt("/settings/transfers");
    const downloads = await screen.findByLabelText("Concurrent downloads");
    await user.clear(downloads);
    await user.type(downloads, "8");
    const sections = screen.getByRole("navigation", { name: "Sections" });
    await user.click(within(sections).getByRole("link", { name: "Network" }));
    expect(await screen.findByRole("region", { name: "Network" })).toBeInTheDocument();
    expect(screen.getByText("1 unsaved change")).toBeInTheDocument();
    await user.click(within(sections).getByRole("link", { name: "Transfers" }));
    expect(await screen.findByLabelText("Concurrent downloads")).toHaveValue(8);
  });

  it("asks before the browser leaves while edits are unsaved, from any page", async () => {
    serve({ "GET /api/v1/admin/config": () => json(view([DOWNLOADS])) });
    const user = userEvent.setup();
    renderAt("/settings/transfers");
    const leave = () => {
      const event = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    expect(leave()).toBe(false);
    const downloads = await screen.findByLabelText("Concurrent downloads");
    await user.clear(downloads);
    await user.type(downloads, "8");
    await user.click(screen.getAllByRole("link", { name: "Audit log" })[0]!);
    expect(await screen.findByRole("heading", { name: "Audit log", level: 1 })).toBeInTheDocument();
    expect(leave()).toBe(true);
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
    renderAt("/settings/transfers");
    const downloads = await screen.findByLabelText("Concurrent downloads");
    await user.clear(downloads);
    await user.type(downloads, "-1");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Input should be greater than or equal to 0")).toBeInTheDocument();
    expect(screen.getByText("Nothing was saved: correct the highlighted settings.")).toBeInTheDocument();
    expect(downloads).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText("1 unsaved change")).toBeInTheDocument();
  });

  it("opens the section of a refused setting saved from another section", async () => {
    serve({
      "GET /api/v1/admin/config": () => json(view([PORT, DOWNLOADS])),
      [PATCH]: () =>
        json(
          {
            error: "HSYNC-1000",
            message: "Some values are not valid",
            details: { fields: { HSYNC_MAX_CONCURRENT_DOWNLOADS: "Too many" } },
          },
          400,
        ),
    });
    const user = userEvent.setup();
    renderAt("/settings/transfers");
    const downloads = await screen.findByLabelText("Concurrent downloads");
    await user.clear(downloads);
    await user.type(downloads, "9");
    const sections = screen.getByRole("navigation", { name: "Sections" });
    await user.click(within(sections).getByRole("link", { name: "Network" }));
    await screen.findByRole("region", { name: "Network" });
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Too many")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Transfers" })).toBeInTheDocument();
  });

  it("restores a default, and an edit back to the current value is no edit", async () => {
    serve({ "GET /api/v1/admin/config": () => json(view([DELTA])), [PATCH]: () => json(view([DELTA])) });
    const user = userEvent.setup();
    renderAt("/settings/transfers");
    const toggle = await screen.findByRole("switch", { name: "Delta transfers" });
    await user.click(toggle);
    expect(screen.getByText("1 unsaved change")).toBeInTheDocument();
    await user.click(toggle);
    expect(screen.queryByText(/unsaved change/)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Restore default" }));
    expect(toggle).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await sent(PATCH)[0]!.clone().json()).toEqual({ values: { HSYNC_DELTA_ENABLED: null } });
  });

  it("names the settings that wait for a restart, on every section", async () => {
    serve({
      "GET /api/v1/admin/config": () =>
        json(view([PORT, { ...UPLOAD, value: 20 * 1024 ** 3, source: "console", pending_restart: true, running_value: 10 * 1024 ** 3 }])),
    });
    renderAt("/settings/network");
    expect(await screen.findByText(/^Some changes apply at the next restart: Largest file\./)).toBeInTheDocument();
  });

  it("searches every section by label, variable or help, and filters to the changed ones", async () => {
    serve({ "GET /api/v1/admin/config": () => json(view([PORT, DOWNLOADS, DELTA])) });
    const user = userEvent.setup();
    renderAt("/settings/network");
    await screen.findByRole("region", { name: "Network" });
    const search = screen.getByRole("searchbox", { name: "Filter settings" });

    await user.type(search, "downloads");
    expect(screen.getByRole("region", { name: "Transfers" })).toBeInTheDocument();
    expect(screen.getByLabelText("Concurrent downloads")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Network" })).not.toBeInTheDocument();

    await user.clear(search);
    await user.type(search, "hsync_port");
    expect(screen.getByRole("heading", { name: "Port" })).toBeInTheDocument();

    await user.clear(search);
    await user.click(screen.getByLabelText("Only changed"));
    expect(screen.getByRole("switch", { name: "Delta transfers" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Concurrent downloads")).not.toBeInTheDocument();

    await user.type(search, "nothing-like-this");
    expect(screen.getByText("No setting matches.")).toBeInTheDocument();
  });
});

// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { Users } from "lucide-react";

import { json } from "../test/fetch";
import { renderAt, serve } from "../test/harness";
import { isPaletteShortcut, rankCommands, type Command } from "./CommandPalette";

const account = (id: string, name: string) => ({
  id,
  name,
  role: "client",
  status: "active",
  created_at: 1_700_000_000,
  last_used_at: null,
  key_prefix: "hs_" + id,
  key_generation: 1,
  key_expires_at: null,
});

const command = (label: string, group: Command["group"] = "palette.pages"): Command => ({
  id: label,
  group,
  label,
  icon: Users,
  run: () => {},
});

describe("rankCommands", () => {
  const all = ["Backup laptop", "Photos", "Laptop", "Àudit"].map((label) => command(label));

  it("keeps everything for an empty query", () => {
    expect(rankCommands(all, "  ").map((c) => c.label)).toEqual(["Backup laptop", "Photos", "Laptop", "Àudit"]);
  });

  it("puts prefix matches first, ignoring case and accents", () => {
    expect(rankCommands(all, "LAP").map((c) => c.label)).toEqual(["Laptop", "Backup laptop"]);
    expect(rankCommands(all, "aud").map((c) => c.label)).toEqual(["Àudit"]);
    expect(rankCommands(all, "zzz")).toEqual([]);
  });

  it("keeps each group together", () => {
    const mixed = [command("Accounts"), command("Audit log"), command("admin", "palette.accounts"), command("Dashboard")];
    expect(rankCommands(mixed, "a").map((c) => c.label)).toEqual(["Accounts", "Audit log", "Dashboard", "admin"]);
  });
});

describe("isPaletteShortcut", () => {
  const key = (init: KeyboardEventInit) => new KeyboardEvent("keydown", init);

  it("accepts Ctrl+K and Cmd+K only", () => {
    expect(isPaletteShortcut(key({ key: "k", ctrlKey: true }))).toBe(true);
    expect(isPaletteShortcut(key({ key: "K", metaKey: true }))).toBe(true);
    expect(isPaletteShortcut(key({ key: "k" }))).toBe(false);
    expect(isPaletteShortcut(key({ key: "k", ctrlKey: true, shiftKey: true }))).toBe(false);
  });
});

describe("command palette", () => {
  it("opens with Ctrl+K and goes to a page", async () => {
    serve();
    renderAt();
    await screen.findByRole("heading", { name: "Dashboard" });
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const input = await screen.findByRole("combobox", { name: "Go to" });
    await userEvent.type(input, "audit{Enter}");
    expect(await screen.findByRole("heading", { name: "Audit log" })).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Go to" })).not.toBeInTheDocument();
  });

  it("finds an account and opens the filtered list", async () => {
    serve({
      "GET /api/v1/admin/clients": () => json({ clients: [account("a-1", "laptop"), account("a-2", "nas")] }),
    });
    renderAt();
    await userEvent.click(await screen.findByRole("button", { name: /Search/ }));
    const input = screen.getByRole("combobox", { name: "Go to" });
    await userEvent.type(input, "lapt");
    const list = screen.getByRole("listbox");
    const option = await within(list).findByRole("option", { name: /laptop/ });
    expect(option).toHaveAttribute("aria-selected", "true");
    expect(input).toHaveAttribute("aria-activedescendant", option.id);
    await userEvent.keyboard("{Enter}");
    expect(await screen.findByLabelText("Filter by name")).toHaveValue("laptop");
    expect(screen.queryByRole("cell", { name: "nas" })).not.toBeInTheDocument();
  });

  it("moves with the arrows and opens a bucket", async () => {
    serve({
      "GET /api/v1/admin/buckets": () =>
        json({
          buckets: [
            { name: "photos", on_disk: true, members: [], owner: null },
            { name: "photos-old", on_disk: true, members: [], owner: null },
          ],
        }),
    });
    renderAt();
    await screen.findByRole("heading", { name: "Dashboard" });
    fireEvent.keyDown(window, { key: "k", metaKey: true });
    const input = await screen.findByRole("combobox", { name: "Go to" });
    await userEvent.type(input, "photos");
    await screen.findByRole("option", { name: /photos-old/ });
    await userEvent.keyboard("{ArrowDown}{Enter}");
    expect(await screen.findByRole("heading", { name: "photos-old" })).toBeInTheDocument();
  });

  it("says when nothing matches and closes with Escape", async () => {
    serve();
    renderAt();
    await screen.findByRole("heading", { name: "Dashboard" });
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const input = await screen.findByRole("combobox", { name: "Go to" });
    await userEvent.type(input, "zzzz");
    expect(screen.getByText("Nothing matches.")).toBeInTheDocument();
    expect(input).not.toHaveAttribute("aria-activedescendant");
    fireEvent(screen.getByRole("dialog", { name: "Go to" }), new Event("cancel", { cancelable: true }));
    expect(screen.queryByRole("combobox", { name: "Go to" })).not.toBeInTheDocument();
  });
});

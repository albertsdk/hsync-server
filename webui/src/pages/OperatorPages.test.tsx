// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { json } from "../test/fetch";
import { renderAt, sent, serve } from "../test/harness";
import { formatSetting } from "./SettingsPage";

describe("connections", () => {
  it("disconnects one session by bucket and id", async () => {
    serve({
      "GET /api/v1/admin/connections": () =>
        json([
          {
            cid: "c/1",
            bucket: "photos",
            account_id: "a1",
            account_name: "laptop",
            address: "10.0.0.5",
            connected_at: 1_700_000_000,
          },
        ]),
      "DELETE /api/v1/admin/connections/photos/c%2F1": () => new Response(null, { status: 204 }),
    });
    const user = userEvent.setup();
    renderAt("/connections");
    await user.click(await screen.findByRole("button", { name: "Disconnect: laptop, photos" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Disconnect" }));
    expect(await screen.findByText("Connection closed.")).toBeInTheDocument();
    expect(sent("DELETE /api/v1/admin/connections/photos/c%2F1")).toHaveLength(1);
  });
});

describe("audit log", () => {
  const entry = (id: number) => ({
    id,
    at: 1_700_000_000,
    actor_id: "a1",
    actor_name: `actor${id}`,
    via: "session",
    method: "POST",
    path: "/api/v1/admin/clients",
    status: 201,
    address: "127.0.0.1",
  });

  it("pages backwards with next_before", async () => {
    serve({
      "GET /api/v1/admin/audit": (request) => {
        const before = new URL(request.url).searchParams.get("before");
        return before === "2"
          ? json({ entries: [entry(1)], next_before: null })
          : json({ entries: [entry(3), entry(2)], next_before: 2 });
      },
    });
    const user = userEvent.setup();
    renderAt("/audit");
    expect(await screen.findByText("actor3")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Load more" }));
    expect(await screen.findByText("actor1")).toBeInTheDocument();
    expect(screen.getByText("No older entries.")).toBeInTheDocument();
  });
});

describe("settings", () => {
  it("formats values as an env-file would", () => {
    expect(formatSetting(null)).toBeNull();
    expect(formatSetting("")).toBeNull();
    expect(formatSetting("<redacted>")).toBe("<redacted>");
    expect(formatSetting(9753)).toBe("9753");
    expect(formatSetting(false)).toBe("false");
    expect(formatSetting(["a", "b"])).toBe('["a","b"]');
  });

  it("filters to the changed settings", async () => {
    serve({
      "GET /api/v1/admin/config": () =>
        json([
          { name: "HSYNC_PORT", value: 9753, default: 9753, overridden: false, description: "Port" },
          { name: "HSYNC_ADMIN_KEY", value: "<redacted>", default: null, overridden: true, description: null },
        ]),
    });
    const user = userEvent.setup();
    renderAt("/settings");
    expect(await screen.findByText("HSYNC_PORT")).toBeInTheDocument();
    await user.click(screen.getByLabelText("Only changed"));
    expect(screen.queryByText("HSYNC_PORT")).not.toBeInTheDocument();
    expect(screen.getByText("<redacted>")).toBeInTheDocument();
  });
});

describe("bucket history", () => {
  it("restores an entry, overwriting only when asked", async () => {
    const restore = "POST /api/v1/admin/buckets/photos/history/e1/restore";
    serve({
      "GET /api/v1/buckets/photos/members": () => json({ bucket: "photos", members: [] }),
      "GET /api/v1/admin/buckets/photos/history": () =>
        json({
          bucket: "photos",
          storage_bytes: 10,
          entries: [
            { entry_id: "e1", path: "docs/a.txt", size: 10, recorded_at: 1_700_000_000, reason: "overwrite", cid: null },
          ],
        }),
      [restore]: () => json({ status: "restored", path: "docs/a.txt", size: 10 }),
    });
    const user = userEvent.setup();
    renderAt("/buckets/photos");
    await user.click(await screen.findByRole("button", { name: "Restore: docs/a.txt" }));
    const dialog = await screen.findByRole("dialog", { name: "Restore this version?" });
    await user.click(within(dialog).getByRole("checkbox"));
    await user.click(within(dialog).getByRole("button", { name: "Restore" }));
    expect(await screen.findByText("Version restored.")).toBeInTheDocument();
    expect(await sent(restore)[0]!.clone().json()).toEqual({ overwrite: true });
  });
});

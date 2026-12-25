// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { json } from "../test/fetch";
import { renderAt, sent, serve } from "../test/harness";

describe("connections", () => {
  const connection = (cid: string, device_name: string) => ({
    cid,
    bucket: "photos",
    account_id: "a1",
    account_name: "alice",
    device_name,
    address: "10.0.0.5",
    connected_at: 1_700_000_000,
  });

  it("filters by device name and shows the id under equal names", async () => {
    serve({
      "GET /api/v1/admin/connections": () =>
        json([connection("cid-1", "NAS"), connection("cid-2", "NAS"), connection("cid-3", "Phone")]),
    });
    const user = userEvent.setup();
    renderAt("/connections");
    expect(await screen.findByRole("columnheader", { name: "Device" })).toBeInTheDocument();
    expect(screen.getByText("Phone")).toBeInTheDocument();
    await user.type(screen.getByRole("searchbox"), "nas");
    expect(screen.queryByText("Phone")).not.toBeInTheDocument();
    expect(screen.getAllByText("NAS")).toHaveLength(2);
    expect(screen.getByText("cid-1")).toBeInTheDocument();
    expect(screen.getByText("cid-2")).toBeInTheDocument();
  });

  it("disconnects one session by bucket and id", async () => {
    serve({
      "GET /api/v1/admin/connections": () => json([connection("c/1", "Laptop")]),
      "DELETE /api/v1/admin/connections/photos/c%2F1": () => new Response(null, { status: 204 }),
    });
    const user = userEvent.setup();
    renderAt("/connections");
    await user.click(await screen.findByRole("button", { name: "Disconnect: alice, Laptop, photos" }));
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

const OWNER = { id: "o1", name: "alice", role: "owner" };

function inventory(name: string, onDisk: boolean) {
  return { name, on_disk: onDisk, owner: OWNER, members: [{ id: "m1", name: "bob", role: "member" }] };
}

function historyPage(reason: "overwrite" | "delete" = "overwrite") {
  return {
    bucket: "photos",
    storage_bytes: 10,
    total: 1,
    next_cursor: null,
    entries: [
      { entry_id: "e1", path: "docs/a.txt", size: 10, recorded_at: 1_700_000_000, reason, cid: null },
    ],
  };
}

describe("bucket detail", () => {
  it("lists a ghost bucket's members and history but offers only its deletion", async () => {
    serve({
      "GET /api/v1/admin/buckets": () => json({ buckets: [inventory("photos", false)] }),
      "GET /api/v1/admin/buckets/photos/history": () => json(historyPage()),
    });
    renderAt("/buckets/photos");
    expect(await screen.findByText("bob")).toBeInTheDocument();
    expect(screen.getByText("alice")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add member" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove/ })).not.toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Restore: docs/a.txt" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Delete bucket" })).toBeEnabled();
  });

  it("says so when the server has no such bucket", async () => {
    serve();
    renderAt("/buckets/nowhere");
    expect(await screen.findByText("The server has no bucket named nowhere.")).toBeInTheDocument();
  });

  it("filters the history on the server", async () => {
    const seen: string[] = [];
    serve({
      "GET /api/v1/admin/buckets": () => json({ buckets: [inventory("photos", true)] }),
      "GET /api/v1/admin/buckets/photos/history": (request: Request) => {
        seen.push(new URL(request.url).searchParams.get("q") ?? "");
        return json(historyPage());
      },
    });
    const user = userEvent.setup();
    renderAt("/buckets/photos");
    await user.type(await screen.findByRole("searchbox", { name: "Filter by path" }), "docs");
    expect(await screen.findByText("1 version matches.")).toBeInTheDocument();
    expect(seen).toContain("docs");
  });
});

describe("bucket history", () => {
  it("restores an overwritten version over the newer file unless told not to", async () => {
    const restore = "POST /api/v1/admin/buckets/photos/history/e1/restore";
    serve({
      "GET /api/v1/admin/buckets": () => json({ buckets: [inventory("photos", true)] }),
      "GET /api/v1/admin/buckets/photos/history": () => json(historyPage("overwrite")),
      [restore]: () => json({ status: "restored", path: "docs/a.txt", size: 10 }),
    });
    const user = userEvent.setup();
    renderAt("/buckets/photos");
    await user.click(await screen.findByRole("button", { name: "Restore: docs/a.txt" }));
    const dialog = await screen.findByRole("dialog", { name: "Restore this version?" });
    expect(within(dialog).getByRole("checkbox")).toBeChecked();
    await user.click(within(dialog).getByRole("button", { name: "Restore" }));
    expect(await screen.findByText("Version restored.")).toBeInTheDocument();
    expect(await sent(restore)[0]!.clone().json()).toEqual({ overwrite: true });
  });

  it("offers to replace the file when a deleted version's path is taken", async () => {
    const restore = "POST /api/v1/admin/buckets/photos/history/e1/restore";
    let attempts = 0;
    serve({
      "GET /api/v1/admin/buckets": () => json({ buckets: [inventory("photos", true)] }),
      "GET /api/v1/admin/buckets/photos/history": () => json(historyPage("delete")),
      [restore]: () =>
        ++attempts === 1
          ? json({ error: "HSYNC-3004", message: "occupied", details: { reason: "path_occupied" } }, 409)
          : json({ status: "restored", path: "docs/a.txt", size: 10 }),
    });
    const user = userEvent.setup();
    renderAt("/buckets/photos");
    await user.click(await screen.findByRole("button", { name: "Restore: docs/a.txt" }));
    const dialog = await screen.findByRole("dialog", { name: "Restore this version?" });
    const overwrite = within(dialog).getByRole("checkbox");
    expect(overwrite).not.toBeChecked();
    await user.click(within(dialog).getByRole("button", { name: "Restore" }));
    expect(await within(dialog).findByRole("checkbox", { checked: true })).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Restore" }));
    expect(await screen.findByText("Version restored.")).toBeInTheDocument();
    const bodies = await Promise.all(sent(restore).map((request) => request.clone().json()));
    expect(bodies).toEqual([{ overwrite: false }, { overwrite: true }]);
  });
});

describe("dashboard", () => {
  it("does not say all is well when a check could not run", async () => {
    serve({
      "GET /api/v1/admin/clients": () => json({ error: "HSYNC-5000", message: "boom" }, 500),
    });
    renderAt("/");
    expect(
      await screen.findByText("Some checks could not run: The server could not complete the request: see its log."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Nothing needs your attention.")).not.toBeInTheDocument();
  });
});

// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { json } from "../test/fetch";
import { SESSION, UPDATE, renderAt, sent, serve } from "../test/harness";

const CHECK = "POST /api/v1/admin/update/check";
const RELEASE = "https://github.com/albertsdk/hsync-server/releases/tag/v1.1.0";
const NEWER = {
  ...UPDATE,
  latest_version: "1.1.0",
  update_available: true,
  release_url: RELEASE,
  checked_at: 1_700_000_000,
};

async function panel() {
  return within((await screen.findByRole("heading", { name: /^Updates/ })).closest("div")!.parentElement!);
}

describe("release check", () => {
  it("before any check says so and links the setting that turns it on", async () => {
    serve();
    renderAt("/");
    const card = await panel();
    expect(await card.findByText("Not checked yet.")).toBeInTheDocument();
    expect(card.getByText(/Automatic checks are off/)).toBeInTheDocument();
    expect(card.getByRole("link", { name: "Turn them on in Settings" })).toHaveAttribute("href", "/settings/network");
    expect(sent(CHECK)).toHaveLength(0);
  });

  it("checks on demand and reports the newer release in the panel and the alerts", async () => {
    serve({ [CHECK]: () => json(NEWER) });
    const user = userEvent.setup();
    renderAt("/");
    const card = await panel();
    await user.click(await card.findByRole("button", { name: "Check now" }));

    const message = "hsync-server 1.1.0 is available; this server runs 1.0.0.";
    expect(await card.findByText(message)).toBeInTheDocument();
    expect(card.getByText("Update available")).toBeInTheDocument();
    expect(card.getByRole("link", { name: "Release notes" })).toHaveAttribute("href", RELEASE);
    expect(screen.getAllByText(message)).toHaveLength(2);
    expect(sent(CHECK)).toHaveLength(1);
    expect(sent(CHECK)[0]!.headers.get("X-HSYNC-CSRF")).toBe(SESSION.csrf_token);
  });

  it("shows an up-to-date server and the automatic schedule", async () => {
    serve({
      "GET /api/v1/admin/update": () =>
        json({ ...UPDATE, latest_version: "1.0.0", checked_at: 1_700_000_000, automatic: true }),
    });
    renderAt("/");
    const card = await panel();
    expect(await card.findByText("This server runs the newest release, 1.0.0.")).toBeInTheDocument();
    expect(card.getByText("Up to date")).toBeInTheDocument();
    expect(card.getByText("Checked automatically at startup and every 24 hours.")).toBeInTheDocument();
    expect(card.queryByRole("link", { name: "Release notes" })).not.toBeInTheDocument();
  });

  it("reports a check that could not reach GitHub", async () => {
    serve({ [CHECK]: () => json({ ...UPDATE, checked_at: 1_700_000_000, failed: true }) });
    const user = userEvent.setup();
    renderAt("/");
    const card = await panel();
    await user.click(await card.findByRole("button", { name: "Check now" }));
    expect(await card.findByText("The last check could not reach GitHub.")).toBeInTheDocument();
    expect(card.queryByText("Not checked yet.")).not.toBeInTheDocument();
  });

  it("explains a refused check", async () => {
    serve({ [CHECK]: () => json({ detail: "Too many requests" }, 429) });
    const user = userEvent.setup();
    renderAt("/");
    const card = await panel();
    await user.click(await card.findByRole("button", { name: "Check now" }));
    expect(await card.findByRole("alert")).toBeInTheDocument();
  });
});

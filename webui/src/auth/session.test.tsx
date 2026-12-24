// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { act, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { BACKGROUND_HEADER } from "../api/client";
import { json } from "../test/fetch";
import { renderAt, sent, serve, SESSION } from "../test/harness";

const IDLE_SECONDS = 120;

afterEach(() => {
  vi.useRealTimers();
});

function serveShortSession(routes = {}) {
  serve({
    "GET /api/v1/admin/session": () => json({ ...SESSION, idle_timeout_seconds: IDLE_SECONDS }),
    "DELETE /api/v1/admin/session": () => new Response(null, { status: 204 }),
    ...routes,
  });
}

describe("idle lifetime", () => {
  it("ends the session once nobody has used the console for it", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"], shouldAdvanceTime: true });
    serveShortSession();
    renderAt();
    await screen.findByRole("heading", { name: "Dashboard" });

    await act(() => vi.advanceTimersByTimeAsync((IDLE_SECONDS + 30) * 1000));

    expect(await screen.findByText("Your session ended. Sign in again.")).toBeInTheDocument();
    expect(sent("DELETE /api/v1/admin/session")).toHaveLength(1);
    // The dashboard kept refreshing meanwhile, without counting as activity.
    const refreshes = sent("GET /api/v1/admin/overview");
    expect(refreshes.length).toBeGreaterThan(1);
    expect(refreshes.at(-1)!.headers.get(BACKGROUND_HEADER)).toBe("1");
  });

  it("lasts while the operator uses the console", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"], shouldAdvanceTime: true });
    serveShortSession();
    renderAt();
    await screen.findByRole("heading", { name: "Dashboard" });

    for (let step = 0; step < 4; step += 1) {
      await act(() => vi.advanceTimersByTimeAsync((IDLE_SECONDS / 2) * 1000));
      fireEvent.pointerDown(document.body);
    }

    expect(screen.getByRole("heading", { name: "Dashboard" })).toBeInTheDocument();
    expect(sent("DELETE /api/v1/admin/session")).toHaveLength(0);
  });
});

describe("logout", () => {
  it("stays signed in and says so when the server does not answer", async () => {
    serve({
      "DELETE /api/v1/admin/session": () => {
        throw new TypeError("Failed to fetch");
      },
    });
    renderAt();
    await screen.findByRole("heading", { name: "Dashboard" });
    fireEvent.click(screen.getAllByRole("button", { name: "Log out" })[0]!);
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not log out");
    expect(screen.getByRole("heading", { name: "Dashboard" })).toBeInTheDocument();
  });

  it("signs out when the server confirms", async () => {
    serveShortSession();
    renderAt();
    await screen.findByRole("heading", { name: "Dashboard" });
    fireEvent.click(screen.getAllByRole("button", { name: "Log out" })[0]!);
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });
});

// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { CSRF_HEADER } from "./api/client";
import { json } from "./test/fetch";
import { renderAt, SESSION, sent, serve } from "./test/harness";

/** A server where nobody is signed in until a login with *goodToken*. */
function serveSignedOut(goodToken: string | null = null) {
  let signedIn = false;
  serve({
    "GET /api/v1/admin/session": () =>
      signedIn ? json(SESSION) : json({ detail: "Not authenticated" }, 401),
    "POST /api/v1/admin/session": async (request) => {
      const { token } = (await request.clone().json()) as { token: string };
      if (token !== goodToken) return json({ detail: "Invalid token" }, 401);
      signedIn = true;
      return json(SESSION, 201);
    },
    "DELETE /api/v1/admin/session": () => {
      signedIn = false;
      return new Response(null, { status: 204 });
    },
  });
}

describe("sign-in", () => {
  it("rejects a bad token and clears the field", async () => {
    serveSignedOut();
    const user = userEvent.setup();
    renderAt();
    const field = await screen.findByLabelText("Admin token");
    await user.type(field, "hs_wrong");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("This token is not valid.")).toBeInTheDocument();
    expect(field).toHaveValue("");
  });

  it("opens the dashboard and sends the CSRF token afterwards", async () => {
    serveSignedOut("hs_good");
    const user = userEvent.setup();
    renderAt();
    await user.type(await screen.findByLabelText("Admin token"), "hs_good");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeInTheDocument();

    // The sidebar and the narrow-screen bar each carry one; CSS shows only one.
    await user.click(screen.getAllByRole("button", { name: "Log out" })[0]!);
    expect(await screen.findByLabelText("Admin token")).toBeInTheDocument();
    const [logout] = sent("DELETE /api/v1/admin/session");
    expect(logout!.headers.get(CSRF_HEADER)).toBe("csrf-xyz");
  });

  it("restores a live session on load", async () => {
    serve();
    renderAt();
    expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeInTheDocument();
  });

  it("returns to sign-in when the session ends", async () => {
    serve({ "GET /api/v1/admin/overview": () => json({ detail: "Not authenticated" }, 401) });
    renderAt();
    expect(await screen.findByText("Your session ended. Sign in again.")).toBeInTheDocument();
  });
});

describe("accounts", () => {
  it("does not offer to rotate, disable or delete the signed-in account", async () => {
    const account = (id: string, name: string) => ({
      id,
      name,
      role: "admin",
      status: "active",
      created_at: 1_700_000_000,
      last_used_at: null,
      key_prefix: "hs_" + id,
      key_generation: 1,
      key_expires_at: null,
    });
    serve({
      "GET /api/v1/admin/clients": () =>
        json({ clients: [account("admin-1", "ops"), account("other-1", "backup")] }),
    });
    renderAt("/accounts");
    for (const action of ["Rotate key", "Disable", "Delete"]) {
      expect(await screen.findByRole("button", { name: `${action}: ops` })).toBeDisabled();
      expect(screen.getByRole("button", { name: `${action}: backup` })).toBeEnabled();
    }
  });
});

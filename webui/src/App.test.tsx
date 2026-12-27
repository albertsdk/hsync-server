// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { screen, waitFor, within } from "@testing-library/react";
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
  const account = (id: string, name: string, patch: Record<string, unknown> = {}) => ({
    id,
    name,
    role: "admin",
    status: "active",
    created_at: 1_700_000_000,
    last_used_at: null,
    key_prefix: "hs_" + id,
    key_generation: 1,
    key_expires_at: null,
    ...patch,
  });

  it("does not offer to rotate, demote, disable or delete the signed-in account", async () => {
    serve({
      "GET /api/v1/admin/clients": () =>
        json({ clients: [account("admin-1", "ops"), account("other-1", "backup")] }),
    });
    renderAt("/accounts");
    for (const action of ["Rotate key", "Change role", "Disable", "Delete"]) {
      expect(await screen.findByRole("button", { name: `${action}: ops` })).toBeDisabled();
      expect(screen.getByRole("button", { name: `${action}: backup` })).toBeEnabled();
    }
  });

  it("keeps the built-in admin from being deleted or demoted", async () => {
    serve({
      "GET /api/v1/admin/clients": () =>
        json({ clients: [account("admin-1", "ops"), account("HsyncAdminBuiltinId01", "admin")] }),
    });
    renderAt("/accounts");
    expect(await screen.findByRole("button", { name: "Delete: admin" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Change role: admin" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Disable: admin" })).toBeEnabled();
  });

  it("rotates a key keeping its expiry to the second unless the operator changes it", async () => {
    const expires = Math.floor(new Date(2099, 5, 30, 12, 34).getTime() / 1000);
    const rotate = "POST /api/v1/admin/clients/other-1/rotate-key";
    serve({
      "GET /api/v1/admin/clients": () =>
        json({ clients: [account("admin-1", "ops"), account("other-1", "backup", { key_expires_at: expires })] }),
      [rotate]: () => json({ token: "hs_other-1_new", info: "" }),
    });
    const user = userEvent.setup();
    renderAt("/accounts");
    await user.click(await screen.findByRole("button", { name: "Rotate key: backup" }));
    expect(screen.getByRole("radio", { name: /^Keep the current expiry/ })).toBeChecked();
    expect(screen.queryByText(/HSYNC_ADMIN_KEY/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Rotate key" }));
    expect(await screen.findByText("hs_other-1_new")).toBeInTheDocument();
    const body = (await sent(rotate)[0]!.clone().json()) as { expires_at: string; valid_days: null };
    expect(new Date(body.expires_at).getTime()).toBe(expires * 1000);
    expect(body.valid_days).toBeNull();
  });

  it("explains a grace period it cannot send", async () => {
    serve({
      "GET /api/v1/admin/clients": () => json({ clients: [account("admin-1", "ops"), account("other-1", "backup")] }),
    });
    const user = userEvent.setup();
    renderAt("/accounts");
    await user.click(await screen.findByRole("button", { name: "Rotate key: backup" }));
    await user.type(screen.getByLabelText(/grace/i), "99999999999");
    expect(screen.getByText(/^Enter a whole number of seconds, from 1 to/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rotate key" })).toBeDisabled();
  });

  it("does not lift a passed expiry on rotation unless the operator chooses never", async () => {
    const rotate = "POST /api/v1/admin/clients/other-1/rotate-key";
    serve({
      "GET /api/v1/admin/clients": () =>
        json({ clients: [account("admin-1", "ops"), account("other-1", "backup", { key_expires_at: 1_000 })] }),
      [rotate]: () => json({ token: "hs_other-1_new", info: "" }),
    });
    const user = userEvent.setup();
    renderAt("/accounts");
    await user.click(await screen.findByRole("button", { name: "Rotate key: backup" }));
    expect(screen.queryByRole("radio", { name: /^Keep the current expiry/ })).not.toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "On a date" })).toBeChecked();
    expect(screen.getByRole("button", { name: "Rotate key" })).toBeDisabled();
    await user.click(screen.getByRole("radio", { name: "Never" }));
    await user.click(screen.getByRole("button", { name: "Rotate key" }));
    expect(await screen.findByText("hs_other-1_new")).toBeInTheDocument();
    expect(await sent(rotate)[0]!.clone().json()).toEqual({ grace_seconds: null, expires_at: null, valid_days: null });
  });

  it("saves an expiry only when it changes", async () => {
    const expires = Math.floor(new Date(2099, 5, 30, 12).getTime() / 1000);
    serve({
      "GET /api/v1/admin/clients": () =>
        json({ clients: [account("admin-1", "ops"), account("other-1", "backup", { key_expires_at: expires })] }),
    });
    const user = userEvent.setup();
    renderAt("/accounts");
    await user.click(await screen.findByRole("button", { name: "Set expiry: backup" }));
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await user.click(screen.getByRole("radio", { name: "Never" }));
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("warns that rotating the built-in admin retires HSYNC_ADMIN_KEY", async () => {
    serve({
      "GET /api/v1/admin/clients": () =>
        json({ clients: [account("admin-1", "ops"), account("HsyncAdminBuiltinId01", "admin")] }),
    });
    const user = userEvent.setup();
    renderAt("/accounts");
    await user.click(await screen.findByRole("button", { name: "Rotate key: admin" }));
    expect(screen.getByText(/no longer signs in/)).toBeInTheDocument();
  });

  it("refreshes the audit trail and the connections after an account change", async () => {
    serve({
      "GET /api/v1/admin/clients": () =>
        json({ clients: [account("admin-1", "ops"), account("other-1", "backup")] }),
      "POST /api/v1/admin/clients/other-1/disable": () => json({ id: "other-1", status: "disabled" }),
      "DELETE /api/v1/admin/clients/other-1": () => json({ id: "other-1", deleted: true }),
    });
    const user = userEvent.setup();
    const { queryClient } = renderAt("/accounts");
    const seed = () => {
      queryClient.setQueryData(["audit"], { pages: [], pageParams: [] });
      queryClient.setQueryData(["connections"], []);
      queryClient.setQueryData(["history", "owned", ""], { pages: [], pageParams: [] });
    };
    const invalidated = (key: string) => queryClient.getQueryState([key])?.isInvalidated;
    seed();
    await user.click(await screen.findByRole("button", { name: "Disable: backup" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Disable" }));
    expect(await screen.findByText("Account disabled.")).toBeInTheDocument();
    expect(invalidated("audit")).toBe(true);
    expect(invalidated("connections")).toBe(true);
    expect(queryClient.getQueryData(["history", "owned", ""])).toBeDefined();

    seed();
    await user.click(screen.getByRole("button", { name: "Delete: backup" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("checkbox", { name: /Also delete the buckets/ }));
    await user.type(within(dialog).getByLabelText("Type backup to confirm"), "backup");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("Account deleted.")).toBeInTheDocument();
    expect(invalidated("audit")).toBe(true);
    expect(invalidated("connections")).toBe(true);
    // A cascade deletes the owned buckets, and their history with them.
    expect(queryClient.getQueryData(["history", "owned", ""])).toBeUndefined();
  });

  it("refreshes the list when a cascade fails after deleting the account", async () => {
    let deleted = false;
    serve({
      "GET /api/v1/admin/clients": () =>
        json({ clients: [account("admin-1", "ops"), ...(deleted ? [] : [account("other-1", "backup")])] }),
      "DELETE /api/v1/admin/clients/other-1": () => {
        deleted = true;
        return json({ error: "HSYNC-3004", message: "photos could not be removed" }, 500);
      },
    });
    const user = userEvent.setup();
    renderAt("/accounts");
    await user.click(await screen.findByRole("button", { name: "Delete: backup" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Type backup to confirm"), "backup");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Delete: backup" })).not.toBeInTheDocument());
  });

  it("changes a role and translates the server's refusal", async () => {
    const role = "PATCH /api/v1/admin/clients/other-1/role";
    serve({
      "GET /api/v1/admin/clients": () =>
        json({ clients: [account("admin-1", "ops"), account("other-1", "backup")] }),
      [role]: () =>
        json({ error: "HSYNC-3004", message: "Cannot demote the last active admin account.", details: { reason: "last_admin" } }, 409),
    });
    const user = userEvent.setup();
    renderAt("/accounts");
    await user.click(await screen.findByRole("button", { name: "Change role: backup" }));
    await user.selectOptions(screen.getByRole("combobox", { name: "Role" }), "client");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(
      await screen.findByText("Not possible: no other active admin with a valid key would be left."),
    ).toBeInTheDocument();
    expect(await sent(role)[0]!.clone().json()).toEqual({ role: "client" });
  });
});

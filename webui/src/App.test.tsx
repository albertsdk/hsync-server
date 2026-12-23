// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { json, key } from "./test/fetch";

const fetchMock = vi.hoisted(() => {
  const mock = vi.fn<(request: Request) => Promise<Response>>();
  globalThis.fetch = mock as unknown as typeof fetch;
  return mock;
});

import { App } from "./App";
import { CSRF_HEADER } from "./api/client";
import { SessionProvider } from "./auth/session";
import { ToastProvider } from "./components/ui/toast";
import { I18nProvider } from "./i18n";

const SESSION = {
  account_id: "admin-1",
  account_name: "ops",
  csrf_token: "csrf-xyz",
  expires_at: 1_900_000_000,
  idle_timeout_seconds: 1800,
};

const OVERVIEW = {
  version: "1.0.0",
  accounts: { total: 1, active: 1, admins: 1 },
  buckets: 0,
  connections: 0,
  history_bytes: 0,
  uptime_seconds: 120,
  started_at: 1_700_000_000,
  tls: { enabled: true, fingerprint: "sha256:00", not_valid_after: 1_900_000_000 },
  disk: null,
};

let signedIn = false;
let routes: Record<string, (request: Request) => Response>;

beforeEach(() => {
  signedIn = false;
  routes = {
    "GET /api/v1/admin/session": () => (signedIn ? json(SESSION) : json({ detail: "Not authenticated" }, 401)),
    "POST /api/v1/admin/session": () => json({ detail: "Invalid token" }, 401),
    "DELETE /api/v1/admin/session": () => {
      signedIn = false;
      return new Response(null, { status: 204 });
    },
    "GET /api/v1/admin/overview": () => json(OVERVIEW),
    "GET /api/v1/admin/clients": () => json({ clients: [] }),
    "GET /api/v1/admin/buckets": () => json({ buckets: [] }),
  };
  fetchMock.mockImplementation(async (request) => {
    const route = routes[key(request)];
    return route ? route(request) : json({ detail: "Not found" }, 404);
  });
});

afterEach(() => fetchMock.mockReset());

function renderApp(path = "/") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <I18nProvider>
        <ToastProvider>
          <MemoryRouter initialEntries={[path]}>
            <SessionProvider>
              <App />
            </SessionProvider>
          </MemoryRouter>
        </ToastProvider>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

describe("sign-in", () => {
  it("rejects a bad token and clears the field", async () => {
    const user = userEvent.setup();
    renderApp();
    const field = await screen.findByLabelText("Admin token");
    await user.type(field, "hs_wrong");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("This token is not valid.")).toBeInTheDocument();
    expect(field).toHaveValue("");
  });

  it("opens the dashboard and sends the CSRF token afterwards", async () => {
    routes["POST /api/v1/admin/session"] = () => {
      signedIn = true;
      return json(SESSION);
    };
    const user = userEvent.setup();
    renderApp();
    await user.type(await screen.findByLabelText("Admin token"), "hs_good");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeInTheDocument();

    const login = fetchMock.mock.calls.map(([request]) => request).find((r) => key(r) === "POST /api/v1/admin/session")!;
    expect(await login.clone().json()).toEqual({ token: "hs_good" });

    // The sidebar and the narrow-screen bar each carry one; CSS shows only one.
    await user.click(screen.getAllByRole("button", { name: "Log out" })[0]!);
    const logout = fetchMock.mock.calls.map(([request]) => request).find((r) => key(r) === "DELETE /api/v1/admin/session")!;
    expect(logout.headers.get(CSRF_HEADER)).toBe("csrf-xyz");
    expect(await screen.findByLabelText("Admin token")).toBeInTheDocument();
  });

  it("restores a live session on load", async () => {
    signedIn = true;
    renderApp();
    expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeInTheDocument();
  });

  it("returns to sign-in when the session ends", async () => {
    signedIn = true;
    routes["GET /api/v1/admin/overview"] = () => json({ detail: "Not authenticated" }, 401);
    renderApp();
    expect(await screen.findByText("Your session ended. Sign in again.")).toBeInTheDocument();
  });
});

describe("accounts", () => {
  it("does not offer to rotate, disable or delete the signed-in account", async () => {
    signedIn = true;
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
    routes["GET /api/v1/admin/clients"] = () =>
      json({ clients: [account("admin-1", "ops"), account("other-1", "backup")] });
    renderApp("/accounts");
    for (const action of ["Rotate key", "Disable", "Delete"]) {
      expect(await screen.findByRole("button", { name: `${action}: ops` })).toBeDisabled();
      expect(screen.getByRole("button", { name: `${action}: backup` })).toBeEnabled();
    }
  });
});

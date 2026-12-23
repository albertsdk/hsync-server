// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

// Render the whole console against a routed fetch double.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { vi, type Mock } from "vitest";

import { App } from "../App";
import { SessionProvider } from "../auth/session";
import { ToastProvider } from "../components/ui/toast";
import { I18nProvider } from "../i18n";
import { json, key } from "./fetch";

export const fetchMock = globalThis.fetch as unknown as Mock<(request: Request) => Promise<Response>>;

export type Handler = (request: Request) => Response | Promise<Response>;

export const SESSION = {
  account_id: "admin-1",
  account_name: "ops",
  csrf_token: "csrf-xyz",
  expires_at: 1_900_000_000,
  idle_timeout_seconds: 1800,
};

export const OVERVIEW = {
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

/** The release check before any answer. */
export const UPDATE = {
  current_version: "1.0.0",
  latest_version: null,
  update_available: false,
  release_url: null,
  checked_at: null,
  failed: false,
  automatic: false,
};

/**
 * Answer the console's requests from *routes* ("METHOD /path"), on top of a
 * signed-in session and empty lists. Unknown routes answer 404.
 */
export function serve(routes: Record<string, Handler> = {}): void {
  const all: Record<string, Handler> = {
    "GET /api/v1/admin/session": () => json(SESSION),
    "GET /api/v1/admin/overview": () => json(OVERVIEW),
    "GET /api/v1/admin/clients": () => json({ clients: [] }),
    "GET /api/v1/admin/buckets": () => json({ buckets: [] }),
    "GET /api/v1/admin/config": () => json({ entries: [], restart_required: false }),
    "GET /api/v1/admin/activity": () => json({ interval_seconds: 30, samples: [] }),
    "GET /api/v1/admin/update": () => json(UPDATE),
    ...routes,
  };
  vi.mocked(fetchMock).mockReset();
  fetchMock.mockImplementation(async (request) => {
    const handler = all[key(request)];
    return handler ? handler(request) : json({ detail: "Not found" }, 404);
  });
}

/** The requests sent to "METHOD /path", oldest first. */
export function sent(route: string): Request[] {
  return fetchMock.mock.calls.map(([request]) => request).filter((request) => key(request) === route);
}

/** Render the whole console at *path*; the query client is returned for inspection. */
export function renderAt(path = "/") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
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
  return { ...view, queryClient };
}

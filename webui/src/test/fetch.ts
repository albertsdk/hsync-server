// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

// A routed fetch double. Install it with vi.hoisted before the API client is
// imported: openapi-fetch binds globalThis.fetch when the client is created.

export type Route = (request: Request) => Response | undefined;

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

export function key(request: Request): string {
  return `${request.method} ${new URL(request.url).pathname}`;
}

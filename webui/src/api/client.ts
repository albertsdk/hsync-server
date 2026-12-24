// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import createClient, { type Middleware } from "openapi-fetch";

import { isAway } from "../auth/presence";
import type { components, paths } from "./schema";

export type Schemas = components["schemas"];

// Mirrors hsync_common.protocol.rest (HEADER_ADMIN_CSRF, HEADER_ADMIN_BACKGROUND,
// REST_ADMIN_SESSION_PATH).
export const CSRF_HEADER = "X-HSYNC-CSRF";
export const BACKGROUND_HEADER = "X-HSYNC-Background";
export const SESSION_PATH = "/api/v1/admin/session";

const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

/** A refused request, with the server's own code and message when it sent one. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string | null;
  /** Per-field messages of a refused change, keyed by field name. */
  readonly fields: Record<string, string>;
  /** The refusal's stable slug (details.reason), which the console translates. */
  readonly reason: string | null;
  /** The rest of the server's details, such as a count the message names. */
  readonly details: Record<string, unknown>;

  constructor(
    status: number,
    code: string | null,
    message: string,
    fields: Record<string, string> = {},
    details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.fields = fields;
    this.details = details;
    this.reason = typeof details.reason === "string" ? details.reason : null;
  }
}

function fieldMessages(details: unknown): Record<string, string> {
  if (!details || typeof details !== "object") return {};
  const fields = (details as Record<string, unknown>).fields;
  if (!fields || typeof fields !== "object") return {};
  return Object.fromEntries(
    Object.entries(fields as Record<string, unknown>).filter(
      (entry): entry is [string, string] => typeof entry[1] === "string",
    ),
  );
}

/** Build an ApiError from any of the server's error bodies. */
export function toApiError(status: number, body: unknown): ApiError {
  if (body && typeof body === "object") {
    const record = body as Record<string, unknown>;
    const message = [record.message, record.detail, record.error].find(
      (value): value is string => typeof value === "string",
    );
    const code = typeof record.error === "string" && record.error.startsWith("HSYNC-")
      ? record.error
      : null;
    const details =
      record.details && typeof record.details === "object" ? (record.details as Record<string, unknown>) : {};
    return new ApiError(status, code, message ?? `HTTP ${status}`, fieldMessages(details), details);
  }
  return new ApiError(status, null, `HTTP ${status}`);
}

let csrfToken: string | null = null;
let lastForegroundRequest = Date.now();
let onSessionLost: () => void = () => undefined;

/** The CSRF token of the current session; null when signed out. */
export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

/** When the server last saw a request that counts as the operator's activity. */
export function lastForegroundRequestAt(): number {
  return lastForegroundRequest;
}

/** Called when a request answers 401: the session ended on the server. */
export function setSessionLostHandler(handler: () => void): void {
  onSessionLost = handler;
}

const sessionMiddleware: Middleware = {
  onRequest({ request }) {
    if (UNSAFE_METHODS.has(request.method) && csrfToken) {
      request.headers.set(CSRF_HEADER, csrfToken);
    }
    // A refresh while nobody uses the console must not keep its session alive.
    if (isAway()) request.headers.set(BACKGROUND_HEADER, "1");
    else lastForegroundRequest = Date.now();
    return request;
  },
  onResponse({ request, response }) {
    // A failed login is the login form's business, not a lost session.
    if (response.status === 401 && new URL(request.url).pathname !== SESSION_PATH) {
      onSessionLost();
    }
    return response;
  },
};

export const api = createClient<paths>({
  baseUrl: globalThis.location?.origin ?? "",
  credentials: "same-origin",
});
api.use(sessionMiddleware);

/**
 * Unwrap an openapi-fetch result: the data on success, an ApiError otherwise.
 * ``data`` may be undefined for a 204, hence the generic default.
 */
export async function unwrap<T>(
  pending: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await pending;
  if (!response.ok) throw toApiError(response.status, error);
  return data as T;
}

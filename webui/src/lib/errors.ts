// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { ApiError } from "../api/client";
import { en, type MessageKey } from "../i18n/en";

type Translate = (key: MessageKey, params?: Record<string, string | number>) => string;

// Error codes that name their refusal alone (hsync_server.exceptions).
const CODE_REASONS: Record<string, string> = {
  "HSYNC-1001": "invalid_bucket_name",
  "HSYNC-2001": "bucket_not_found",
  "HSYNC-3005": "bucket_quota",
};

function reasonKey(reason: string | null): MessageKey | null {
  if (!reason) return null;
  const key = `error.${reason}`;
  return key in en ? (key as MessageKey) : null;
}

/**
 * A refusal in the console's language. The server names a refusal with a
 * stable slug (details.reason) or an error code; its English message is the
 * last resort, for a refusal the console has no text for.
 */
export function errorText(error: unknown, t: Translate): string {
  if (error instanceof ApiError) {
    const key = reasonKey(error.reason) ?? reasonKey(error.code ? (CODE_REASONS[error.code] ?? null) : null);
    if (key) {
      const count = error.details.owned;
      return t(key, typeof count === "number" ? { count } : undefined);
    }
    if (error.status === 429) return t("error.rate_limited");
    if (error.status === 403) return t("error.forbidden");
    if (error.status >= 500) return t("error.server");
    return error.message;
  }
  // fetch rejects with a TypeError when the server cannot be reached.
  if (error instanceof TypeError) return t("error.network");
  return t("common.unexpectedError");
}

// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

// Mirrors hsync_server.auth_store.credentials.BUILTIN_ADMIN_ID.
export const BUILTIN_ADMIN_ID = "HsyncAdminBuiltinId01";

/** True when the account's key has an expiry that has passed. */
export function keyExpired(account: { key_expires_at?: number | null }, nowMs = Date.now()): boolean {
  return account.key_expires_at != null && account.key_expires_at * 1000 <= nowMs;
}

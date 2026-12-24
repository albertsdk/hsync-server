// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

// Test-only credentials for the throwaway server of the end-to-end tests.
export const E2E_PORT = 9797;
export const E2E_ADMIN_KEY = "e2e0".repeat(16); // 64 hex characters
// hsync_server.auth_store.credentials.BUILTIN_ADMIN_ID
export const E2E_ADMIN_TOKEN = `hs_HsyncAdminBuiltinId01_${E2E_ADMIN_KEY}`;

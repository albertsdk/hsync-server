// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

/**
 * The settings page keeps its unsaved changes in the query cache under this
 * key, so leaving the page does not drop them; signing out clears the cache,
 * and the draft with it.
 */
export const DRAFT_KEY = ["settings-draft"] as const;

/** True when the settings draft in *client*'s cache holds an unsaved change. */
export function hasUnsavedSettings(client: ReturnType<typeof useQueryClient>): boolean {
  const draft = client.getQueryData<Record<string, unknown>>(DRAFT_KEY);
  return draft !== undefined && Object.keys(draft).length > 0;
}

/**
 * Ask before the browser unloads the console while settings are unsaved. It
 * lives in the layout, not the settings page: the draft outlives the page, and
 * a reload from any other page would lose it as well.
 */
export function useUnsavedSettingsGuard(): void {
  const client = useQueryClient();
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {
      if (hasUnsavedSettings(client)) event.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [client]);
}

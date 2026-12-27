// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, unwrap, type Schemas } from "./client";

export const queryKeys = {
  overview: ["overview"] as const,
  accounts: ["accounts"] as const,
  buckets: ["buckets"] as const,
  history: (bucket: string, filter = "") => ["history", bucket, filter] as const,
  connections: ["connections"] as const,
  config: ["config"] as const,
  audit: ["audit"] as const,
  activity: ["activity"] as const,
  update: ["update"] as const,
};

// Live views refresh on their own; the rest refresh on focus and after changes.
const LIVE_REFRESH_MS = 15_000;
// Two console windows on this view stay within the admin rate limit (20/minute).
const CONNECTIONS_REFRESH_MS = 10_000;
const AUDIT_PAGE_SIZE = 100;
const HISTORY_PAGE_SIZE = 100;
// The server checks at most daily on its own: this only picks up its answer.
const UPDATE_REFRESH_MS = 300_000;

export function useOverview() {
  return useQuery({
    queryKey: queryKeys.overview,
    queryFn: () => unwrap(api.GET("/api/v1/admin/overview")),
    refetchInterval: LIVE_REFRESH_MS,
  });
}

export function useAccounts() {
  return useQuery({
    queryKey: queryKeys.accounts,
    queryFn: async () => (await unwrap(api.GET("/api/v1/admin/clients"))).clients,
  });
}

export function useBuckets() {
  return useQuery({
    queryKey: queryKeys.buckets,
    queryFn: async () => (await unwrap(api.GET("/api/v1/admin/buckets"))).buckets,
  });
}

/**
 * Mutations invalidate what they change, plus the overview counters and the
 * audit trail, which records every change the console makes.
 */
function useInvalidate() {
  const client = useQueryClient();
  return (...keys: readonly (readonly string[])[]) =>
    Promise.all(
      [...keys, queryKeys.overview, queryKeys.audit].map((queryKey) =>
        client.invalidateQueries({ queryKey }),
      ),
    );
}

export function useCreateAccount() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (body: Schemas["CreateClientRequest"]) =>
      unwrap(api.POST("/api/v1/admin/clients", { body })),
    onSuccess: () => invalidate(queryKeys.accounts),
  });
}

export function useRotateKey() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: Schemas["RotateKeyRequest"] }) =>
      unwrap(
        api.POST("/api/v1/admin/clients/{client_id}/rotate-key", {
          params: { path: { client_id: id } },
          body,
        }),
      ),
    onSuccess: () => invalidate(queryKeys.accounts),
  });
}

export function useSetExpiry() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: Schemas["SetExpiryRequest"] }) =>
      unwrap(
        api.PATCH("/api/v1/admin/clients/{client_id}/expiry", {
          params: { path: { client_id: id } },
          body,
        }),
      ),
    onSuccess: () => invalidate(queryKeys.accounts),
  });
}

export function useSetRole() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ id, role }: { id: string; role: Schemas["SetRoleRequest"]["role"] }) =>
      unwrap(
        api.PATCH("/api/v1/admin/clients/{client_id}/role", {
          params: { path: { client_id: id } },
          body: { role },
        }),
      ),
    onSuccess: () => invalidate(queryKeys.accounts),
  });
}

export function useSetAccountEnabled() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => {
      const params = { path: { client_id: id } };
      return unwrap(
        enabled
          ? api.POST("/api/v1/admin/clients/{client_id}/enable", { params })
          : api.POST("/api/v1/admin/clients/{client_id}/disable", { params }),
      );
    },
    // Disabling closes the account's sessions.
    onSuccess: () => invalidate(queryKeys.accounts, queryKeys.connections),
  });
}

export function useDeleteAccount() {
  const client = useQueryClient();
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ id, cascade }: { id: string; cascade: boolean }) =>
      unwrap(
        api.DELETE("/api/v1/admin/clients/{client_id}", {
          params: { path: { client_id: id }, query: { cascade } },
        }),
      ),
    // The account's sessions close; a cascade takes its buckets' history along.
    // On an error too: a cascade that could not remove a bucket's files answers
    // 500 with the account already deleted.
    onSettled: async (_result, _error, { cascade }) => {
      if (cascade) client.removeQueries({ queryKey: ["history"] });
      await invalidate(queryKeys.accounts, queryKeys.buckets, queryKeys.connections);
    },
  });
}

export function useCreateBucket() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (body: Schemas["CreateBucketRequest"]) =>
      unwrap(api.POST("/api/v1/admin/buckets", { body })),
    onSuccess: () => invalidate(queryKeys.buckets),
  });
}

export function useDeleteBucket() {
  const client = useQueryClient();
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (bucket: string) =>
      unwrap(api.DELETE("/api/v1/buckets/{bucket}", { params: { path: { bucket } } })),
    // The bucket's members and history go with it; its connections are closed.
    onSuccess: async (_result, bucket) => {
      client.removeQueries({ queryKey: ["history", bucket] });
      await invalidate(queryKeys.buckets, queryKeys.connections);
    },
  });
}

export function useGrantMember(bucket: string) {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (clientId: string) =>
      unwrap(
        api.POST("/api/v1/buckets/{bucket}/members", {
          params: { path: { bucket } },
          body: { client_id: clientId },
        }),
      ),
    onSuccess: () => invalidate(queryKeys.buckets),
  });
}

export function useRevokeMember(bucket: string) {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (clientId: string) =>
      unwrap(
        api.DELETE("/api/v1/buckets/{bucket}/members/{client_id}", {
          params: { path: { bucket, client_id: clientId } },
        }),
      ),
    onSuccess: () => invalidate(queryKeys.buckets),
  });
}

export function useSetOwner(bucket: string) {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (clientId: string) =>
      unwrap(
        api.POST("/api/v1/buckets/{bucket}/owner", {
          params: { path: { bucket } },
          body: { client_id: clientId },
        }),
      ),
    onSuccess: () => invalidate(queryKeys.buckets),
  });
}

export function useConnections() {
  return useQuery({
    queryKey: queryKeys.connections,
    queryFn: () => unwrap(api.GET("/api/v1/admin/connections")),
    refetchInterval: CONNECTIONS_REFRESH_MS,
  });
}

export function useCloseConnection() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ bucket, cid }: { bucket: string; cid: string }) =>
      unwrap(
        api.DELETE("/api/v1/admin/connections/{bucket}/{cid}", {
          params: { path: { bucket, cid } },
        }),
      ),
    onSuccess: () => invalidate(queryKeys.connections),
  });
}

export function useConfig() {
  return useQuery({
    queryKey: queryKeys.config,
    queryFn: () => unwrap(api.GET("/api/v1/admin/config")),
  });
}

/** Change settings (null restores a default); the answer is the new view. */
export function useUpdateConfig() {
  const client = useQueryClient();
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (values: Record<string, unknown>) =>
      unwrap(api.PATCH("/api/v1/admin/config", { body: { values } })),
    // The overview reports some settings (the disk reserve), the release check
    // whether it runs on its own.
    onSuccess: async (view) => {
      client.setQueryData(queryKeys.config, view);
      await invalidate(queryKeys.update);
    },
  });
}

/** The audit trail, newest first, one page per "load more". */
export function useAudit() {
  return useInfiniteQuery({
    queryKey: queryKeys.audit,
    initialPageParam: null as number | null,
    queryFn: ({ pageParam }) =>
      unwrap(
        api.GET("/api/v1/admin/audit", {
          params: { query: { limit: AUDIT_PAGE_SIZE, before: pageParam } },
        }),
      ),
    getNextPageParam: (page) => page.next_before ?? null,
  });
}

/** One bucket's preserved versions, newest first, filtered on the server, by page. */
export function useBucketHistory(bucket: string, filter: string) {
  return useInfiniteQuery({
    queryKey: queryKeys.history(bucket, filter),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      unwrap(
        api.GET("/api/v1/admin/buckets/{bucket}/history", {
          params: {
            path: { bucket },
            query: { limit: HISTORY_PAGE_SIZE, cursor: pageParam, q: filter || null },
          },
        }),
      ),
    getNextPageParam: (page) => page.next_cursor ?? null,
  });
}

export function useRestoreEntry(bucket: string) {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ entryId, overwrite }: { entryId: string; overwrite: boolean }) =>
      unwrap(
        api.POST("/api/v1/admin/buckets/{bucket}/history/{entry_id}/restore", {
          params: { path: { bucket, entry_id: entryId } },
          body: { overwrite },
        }),
      ),
    // A restore over an occupied path preserves the replaced bytes first.
    onSuccess: () => invalidate(["history", bucket]),
  });
}

export type PruneTarget = "conflicts" | "backups";

const PRUNE_PATHS = {
  conflicts: "/api/v1/admin/maintenance/prune-conflicts",
  backups: "/api/v1/admin/maintenance/prune-backups",
} as const;

/** Conflict-copy or backup cleanup; a dry run unless *dry_run* is false. */
export function usePrune(target: PruneTarget) {
  const client = useQueryClient();
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (body: Schemas["PruneRequest"]) => unwrap(api.POST(PRUNE_PATHS[target], { body })),
    onSuccess: async (result) => {
      // A conflict copy is deleted like any synced file: its bytes join the history.
      if (!result.dry_run && target === "conflicts") {
        await client.invalidateQueries({ queryKey: ["history"] });
      }
      // A preview is audited as well.
      await invalidate();
    },
  });
}

export function usePruneHistory() {
  const client = useQueryClient();
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (body: Schemas["HistoryPruneRequest"]) =>
      unwrap(api.POST("/api/v1/admin/maintenance/prune-history", { body })),
    onSuccess: async (result) => {
      if (!result.dry_run) await client.invalidateQueries({ queryKey: ["history"] });
      // A preview is audited as well.
      await invalidate();
    },
  });
}

/** The server takes a sample every interval_seconds; poll at that pace. */
export function useActivity() {
  return useQuery({
    queryKey: queryKeys.activity,
    queryFn: () => unwrap(api.GET("/api/v1/admin/activity")),
    refetchInterval: (query) => (query.state.data?.interval_seconds ?? 30) * 1000,
  });
}

/** The server's last release check; reading it never asks GitHub. */
export function useUpdate() {
  return useQuery({
    queryKey: queryKeys.update,
    queryFn: () => unwrap(api.GET("/api/v1/admin/update")),
    refetchInterval: UPDATE_REFRESH_MS,
  });
}

/** Ask the server to look the newest release up now. */
export function useCheckUpdate() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => unwrap(api.POST("/api/v1/admin/update/check")),
    onSuccess: async (info) => {
      client.setQueryData(queryKeys.update, info);
      await client.invalidateQueries({ queryKey: queryKeys.audit });
    },
  });
}

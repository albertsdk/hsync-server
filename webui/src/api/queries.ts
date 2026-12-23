// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, unwrap, type Schemas } from "./client";

export const queryKeys = {
  overview: ["overview"] as const,
  accounts: ["accounts"] as const,
  buckets: ["buckets"] as const,
  members: (bucket: string) => ["members", bucket] as const,
};

// Live views refresh on their own; the rest refresh on focus and after changes.
const LIVE_REFRESH_MS = 15_000;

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

export function useMembers(bucket: string) {
  return useQuery({
    queryKey: queryKeys.members(bucket),
    queryFn: async () =>
      (
        await unwrap(
          api.GET("/api/v1/buckets/{bucket}/members", { params: { path: { bucket } } }),
        )
      ).members,
  });
}

/** Mutations invalidate what they change, plus the overview counters. */
function useInvalidate() {
  const client = useQueryClient();
  return (...keys: readonly (readonly string[])[]) =>
    Promise.all(
      [...keys, queryKeys.overview].map((queryKey) => client.invalidateQueries({ queryKey })),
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
    onSuccess: () => invalidate(queryKeys.accounts),
  });
}

export function useDeleteAccount() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: ({ id, cascade }: { id: string; cascade: boolean }) =>
      unwrap(
        api.DELETE("/api/v1/admin/clients/{client_id}", {
          params: { path: { client_id: id }, query: { cascade } },
        }),
      ),
    onSuccess: () => invalidate(queryKeys.accounts, queryKeys.buckets),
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
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (bucket: string) =>
      unwrap(api.DELETE("/api/v1/buckets/{bucket}", { params: { path: { bucket } } })),
    onSuccess: () => invalidate(queryKeys.buckets),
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
    onSuccess: () => invalidate(queryKeys.members(bucket), queryKeys.buckets),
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
    onSuccess: () => invalidate(queryKeys.members(bucket), queryKeys.buckets),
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
    onSuccess: () => invalidate(queryKeys.members(bucket), queryKeys.buckets),
  });
}

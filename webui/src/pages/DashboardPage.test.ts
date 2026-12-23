// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { describe, expect, it } from "vitest";

import type { Schemas } from "../api/client";
import type { MessageKey } from "../i18n/en";
import { translate } from "../i18n";
import { collectAlerts } from "./DashboardPage";

const NOW = 1_700_000_000;
const DAY = 86_400;
const t = (key: MessageKey, params?: Record<string, string | number>) => translate("en", key, params);

function overview(patch: Partial<Schemas["Overview"]> = {}): Schemas["Overview"] {
  return {
    version: "1.0.0",
    accounts: { total: 1, active: 1, admins: 1 },
    buckets: 0,
    connections: 0,
    history_bytes: 0,
    uptime_seconds: 60,
    started_at: NOW - 60,
    tls: { enabled: true, fingerprint: "sha256:00", not_valid_after: NOW + 365 * DAY },
    disk: { total_bytes: 100, free_bytes: 50, reserve_bytes: 10 },
    ...patch,
  };
}

function account(patch: Partial<Schemas["AccountInfo"]> = {}): Schemas["AccountInfo"] {
  return {
    id: "a1",
    name: "laptop",
    role: "client",
    status: "active",
    created_at: NOW - DAY,
    last_used_at: null,
    key_prefix: "hs_abcd",
    key_generation: 1,
    key_expires_at: null,
    ...patch,
  };
}

const keysOf = (alerts: { key: string }[]) => alerts.map((a) => a.key);

describe("collectAlerts", () => {
  it("is empty for a healthy server", () => {
    expect(collectAlerts(overview(), [account()], [], t, "en", NOW)).toEqual([]);
  });

  it("flags TLS off and a certificate near expiry", () => {
    expect(keysOf(collectAlerts(overview({ tls: { enabled: false } }), [], [], t, "en", NOW))).toEqual(["tls"]);
    const expiring = overview({ tls: { enabled: true, not_valid_after: NOW + 5 * DAY } });
    expect(keysOf(collectAlerts(expiring, [], [], t, "en", NOW))).toEqual(["cert"]);
  });

  it("says an expired certificate has expired, and counts in the right number", () => {
    const expired = overview({ tls: { enabled: true, not_valid_after: NOW - 3 * DAY } });
    const [cert] = collectAlerts(expired, [], [], t, "en", NOW);
    expect(cert!.message).toMatch(/^The TLS certificate expired 3 days ago:/);
    const soon = account({ key_expires_at: NOW + DAY });
    expect(collectAlerts(overview(), [soon], [], t, "en", NOW)[0]!.message).toBe(
      "1 account key expires within 14 days.",
    );
  });

  it("separates a disk under the reserve from one nearing it", () => {
    const low = collectAlerts(overview({ disk: { total_bytes: 100, free_bytes: 5, reserve_bytes: 10 } }), [], [], t, "en", NOW);
    expect(low.map((a) => a.message)).toEqual([t("dashboard.alert.diskLow")]);
    const near = collectAlerts(overview({ disk: { total_bytes: 100, free_bytes: 15, reserve_bytes: 10 } }), [], [], t, "en", NOW);
    expect(near.map((a) => a.message)).toEqual([t("dashboard.alert.diskNearReserve")]);
  });

  it("counts active keys expiring soon, not expired or disabled ones", () => {
    const accounts = [
      account({ id: "1", key_expires_at: NOW + 3 * DAY }),
      account({ id: "2", key_expires_at: NOW + 7 * DAY }),
      account({ id: "3", key_expires_at: NOW - DAY }),
      account({ id: "4", key_expires_at: NOW + DAY, status: "disabled" }),
      account({ id: "5", key_expires_at: NOW + 60 * DAY }),
    ];
    const alerts = collectAlerts(overview(), accounts, [], t, "en", NOW);
    expect(alerts.map((a) => a.message)).toEqual([t("dashboard.alert.keysExpiring", { count: 2 })]);
  });

  it("counts buckets without an owner", () => {
    const buckets: Schemas["BucketInventoryItem"][] = [
      { name: "a", on_disk: true, members: [], owner: null },
      { name: "b", on_disk: true, members: [], owner: { id: "1", name: "x", role: "client" } },
    ];
    const alerts = collectAlerts(overview(), [], buckets, t, "en", NOW);
    expect(alerts.map((a) => a.message)).toEqual([t("dashboard.alert.orphans", { count: 1 })]);
  });
});

// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { CheckCircle2, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";

import type { Schemas } from "../api/client";
import { useAccounts, useBuckets, useConfig, useOverview, useUpdate } from "../api/queries";
import { RelativeTime, RichText } from "../components/common";
import { Badge, Card, PageHeader } from "../components/ui/surface";
import { ErrorState, LoadingState, Spinner } from "../components/ui/states";
import { useI18n } from "../i18n";
import { ActivitySection } from "./ActivitySection";
import { keyExpired } from "../lib/accounts";
import { errorText } from "../lib/errors";
import { formatBytes, formatDuration, formatRelative } from "../lib/format";
import { settingText } from "./SettingsPage";
import { UpdateSection } from "./UpdateSection";

const DAY = 86_400;
// Matches the server's own startup warning (hsync_server.__main__._CERT_EXPIRY_WARN_DAYS).
const CERT_WARN_DAYS = 30;
const KEY_WARN_DAYS = 14;

type Overview = Schemas["Overview"];
type Account = Schemas["AccountInfo"];
type Bucket = Schemas["BucketInventoryItem"];
type ConfigView = Schemas["ConfigView"];

interface Alert {
  key: string;
  message: string;
}

/** What needs the operator, derived from the data the views already load. */
export function collectAlerts(
  overview: Overview,
  accounts: Account[],
  buckets: Bucket[],
  config: ConfigView,
  t: ReturnType<typeof useI18n>["t"],
  language: string,
  nowS = Date.now() / 1000,
): Alert[] {
  const alerts: Alert[] = [];
  if (!overview.tls.enabled) alerts.push({ key: "tls", message: t("dashboard.alert.tlsOff") });
  const notAfter = overview.tls.not_valid_after;
  if (notAfter != null && notAfter - nowS < CERT_WARN_DAYS * DAY) {
    const when = formatRelative(notAfter, language, nowS * 1000);
    alerts.push({
      key: "cert",
      message: t(notAfter <= nowS ? "dashboard.alert.certExpired" : "dashboard.alert.certExpiring", { when }),
    });
  }
  const disk = overview.disk;
  if (disk && disk.reserve_bytes > 0) {
    if (disk.free_bytes < disk.reserve_bytes) {
      alerts.push({ key: "disk", message: t("dashboard.alert.diskLow") });
    } else if (disk.free_bytes < disk.reserve_bytes * 2) {
      alerts.push({ key: "disk", message: t("dashboard.alert.diskNearReserve") });
    }
  }
  const expiring = accounts.filter(
    (a) =>
      a.status === "active" &&
      a.key_expires_at != null &&
      a.key_expires_at > nowS &&
      a.key_expires_at - nowS < KEY_WARN_DAYS * DAY,
  ).length;
  if (expiring > 0) alerts.push({ key: "keys", message: t("dashboard.alert.keysExpiring", { count: expiring }) });
  const expired = accounts.filter((a) => a.status === "active" && keyExpired(a, nowS * 1000)).length;
  if (expired > 0) alerts.push({ key: "expired", message: t("dashboard.alert.keysExpired", { count: expired }) });
  const ghosts = buckets.filter((b) => !b.on_disk).length;
  if (ghosts > 0) alerts.push({ key: "ghosts", message: t("dashboard.alert.ghosts", { count: ghosts }) });
  const orphans = buckets.filter((b) => !b.owner).length;
  if (orphans > 0) alerts.push({ key: "orphans", message: t("dashboard.alert.orphans", { count: orphans }) });
  const pending = config.entries.filter((entry) => entry.pending_restart);
  if (pending.length > 0) {
    const names = pending.map((entry) => settingText(t, entry).label).join(", ");
    alerts.push({ key: "restart", message: t("dashboard.alert.restart", { names }) });
  }
  return alerts;
}

function Stat({ label, value, detail }: { label: string; value: ReactNode; detail?: ReactNode }) {
  return (
    <Card className="p-5">
      <dt className="text-sm text-zinc-500">{label}</dt>
      <dd className="mt-1 text-2xl font-semibold tracking-tight">{value}</dd>
      {detail ? <dd className="mt-1 text-xs text-zinc-500">{detail}</dd> : null}
    </Card>
  );
}

export function DashboardPage() {
  const { t, language } = useI18n();
  const overview = useOverview();
  const accounts = useAccounts();
  const buckets = useBuckets();
  const config = useConfig();
  const update = useUpdate();

  if (overview.isPending) return <LoadingState />;
  if (overview.isError) return <ErrorState error={overview.error} onRetry={() => void overview.refetch()} />;

  const data = overview.data;
  // "Nothing needs your attention" only once every check could run.
  const failed = [accounts, buckets, config].find((query) => query.isError)?.error;
  const checking = !failed && (accounts.isPending || buckets.isPending || config.isPending);
  const alerts =
    accounts.data && buckets.data && config.data
      ? collectAlerts(data, accounts.data, buckets.data, config.data, t, language)
      : [];
  if (failed) alerts.push({ key: "failed", message: t("dashboard.alertsFailed", { error: errorText(failed, t) }) });
  const release = update.data;
  if (release?.update_available && release.latest_version) {
    alerts.push({
      key: "update",
      message: t("dashboard.update.newer", { latest: release.latest_version, current: release.current_version }),
    });
  }

  return (
    <>
      <PageHeader title={t("dashboard.title")} />
      <section aria-labelledby="alerts" className="mb-6">
        <h2 id="alerts" className="sr-only">
          {t("dashboard.alerts")}
        </h2>
        {checking ? (
          <p role="status" className="flex items-center gap-2 text-sm text-zinc-500">
            <Spinner className="size-4" />
            {t("common.loading")}
          </p>
        ) : alerts.length === 0 ? (
          <p className="flex items-center gap-2 text-sm text-brand-700 dark:text-brand-500">
            <CheckCircle2 aria-hidden className="size-4" />
            {t("dashboard.allGood")}
          </p>
        ) : (
          <Card className="divide-y divide-amber-200 ring-amber-300 dark:divide-amber-900 dark:ring-amber-900">
            {alerts.map((alert) => (
              <p key={alert.key} className="flex gap-2 p-3 text-sm text-amber-900 dark:text-amber-200">
                <TriangleAlert aria-hidden className="size-4 shrink-0" />
                <span>
                  <RichText text={alert.message} />
                </span>
              </p>
            ))}
          </Card>
        )}
      </section>
      <dl className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        <Stat
          label={t("dashboard.accounts")}
          value={data.accounts.total}
          detail={t("dashboard.accountsDetail", { active: data.accounts.active, admins: data.accounts.admins })}
        />
        <Stat label={t("dashboard.buckets")} value={data.buckets} />
        <Stat label={t("dashboard.connections")} value={data.connections} />
        <Stat
          label={t("dashboard.disk")}
          value={data.disk ? formatBytes(data.disk.free_bytes, language) : t("dashboard.diskUnknown")}
          detail={
            data.disk
              ? t("dashboard.diskDetail", { total: formatBytes(data.disk.total_bytes, language) })
              : undefined
          }
        />
        <Stat label={t("dashboard.history")} value={formatBytes(data.history_bytes, language)} />
        <Stat
          label={t("dashboard.uptime")}
          value={data.uptime_seconds != null ? formatDuration(data.uptime_seconds, language) : "—"}
          detail={`${t("dashboard.version")} ${data.version}`}
        />
      </dl>
      <ActivitySection />
      <Card className="mt-6 p-5">
        <h2 className="flex items-center gap-2 text-sm font-semibold">
          {t("dashboard.tls")}
          <Badge tone={data.tls.enabled ? "success" : "warning"}>
            {data.tls.enabled ? t("dashboard.tlsOn") : t("dashboard.tlsOff")}
          </Badge>
        </h2>
        {data.tls.fingerprint ? (
          <dl className="mt-3 grid gap-3 text-sm sm:grid-cols-[auto_1fr]">
            <dt className="text-zinc-500">{t("dashboard.fingerprint")}</dt>
            <dd className="break-all font-mono text-xs">{data.tls.fingerprint}</dd>
            <dt className="text-zinc-500">{t("dashboard.certificateExpiry")}</dt>
            <dd>
              <RelativeTime unix={data.tls.not_valid_after} />
            </dd>
          </dl>
        ) : null}
      </Card>
      <UpdateSection />
    </>
  );
}

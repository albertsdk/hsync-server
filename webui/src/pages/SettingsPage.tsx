// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { Check, Copy } from "lucide-react";
import { useMemo, useState } from "react";

import { useConfig, useOverview } from "../api/queries";
import { RelativeTime } from "../components/common";
import { Button } from "../components/ui/button";
import { Checkbox, Input } from "../components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "../components/ui/states";
import { Badge, Card, PageHeader, Table, Td, Th } from "../components/ui/surface";
import { useI18n } from "../i18n";

/** A setting's value as the env-file would spell it; null reads as unset. */
export function formatSetting(value: unknown): string | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

function Value({ value }: { value: unknown }) {
  const { t } = useI18n();
  const text = formatSetting(value);
  if (text === null) return <span className="text-zinc-500">{t("settings.unset")}</span>;
  return <code className="break-all font-mono text-xs">{text}</code>;
}

function CopyButton({ text }: { text: string }) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);
  return (
    <Button
      size="sm"
      aria-live="polite"
      onClick={() =>
        void navigator.clipboard.writeText(text).then(() => setCopied(true))
      }
    >
      {copied ? <Check aria-hidden className="size-4" /> : <Copy aria-hidden className="size-4" />}
      {copied ? t("common.copied") : t("common.copy")}
    </Button>
  );
}

function TlsCard() {
  const { t } = useI18n();
  const overview = useOverview();
  if (overview.isPending) return <LoadingState />;
  if (overview.isError) return <ErrorState error={overview.error} onRetry={() => void overview.refetch()} />;
  const tls = overview.data.tls;
  return (
    <Card className="p-5">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold">{t("settings.tls")}</h2>
        <Badge tone={tls.enabled ? "success" : "warning"}>
          {t(tls.enabled ? "dashboard.tlsOn" : "dashboard.tlsOff")}
        </Badge>
      </div>
      {tls.enabled ? (
        <dl className="mt-4 grid gap-4 text-sm sm:grid-cols-[auto_1fr]">
          <dt className="text-zinc-500">{t("dashboard.fingerprint")}</dt>
          <dd className="flex flex-wrap items-center gap-2">
            <code className="break-all font-mono text-xs">{tls.fingerprint ?? "—"}</code>
            {tls.fingerprint ? <CopyButton text={tls.fingerprint} /> : null}
          </dd>
          <dt className="text-zinc-500">{t("dashboard.certificateExpiry")}</dt>
          <dd>
            <RelativeTime unix={tls.not_valid_after} />
          </dd>
        </dl>
      ) : (
        <p className="mt-3 text-sm text-zinc-600 dark:text-zinc-400">{t("dashboard.alert.tlsOff")}</p>
      )}
      <p className="mt-4 text-xs text-zinc-500">{t("settings.tlsHint")}</p>
    </Card>
  );
}

function ConfigTable() {
  const { t } = useI18n();
  const config = useConfig();
  const [filter, setFilter] = useState("");
  const [onlyChanged, setOnlyChanged] = useState(false);

  const rows = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    return (config.data ?? [])
      .filter((entry) => !onlyChanged || entry.overridden)
      .filter(
        (entry) =>
          entry.name.toLowerCase().includes(needle) ||
          (entry.description ?? "").toLowerCase().includes(needle),
      )
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [config.data, filter, onlyChanged]);

  return (
    <Card>
      <div className="flex flex-wrap items-center gap-4 border-b border-zinc-200 p-3 dark:border-zinc-800">
        <Input
          type="search"
          aria-label={t("settings.filter")}
          placeholder={t("settings.filter")}
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          className="max-w-xs"
        />
        <Checkbox
          label={t("settings.onlyChanged")}
          checked={onlyChanged}
          onChange={(event) => setOnlyChanged(event.target.checked)}
        />
      </div>
      {config.isPending ? (
        <LoadingState />
      ) : config.isError ? (
        <ErrorState error={config.error} onRetry={() => void config.refetch()} />
      ) : rows.length === 0 ? (
        <EmptyState message={t("settings.empty")} />
      ) : (
        <Table label={t("settings.config")}>
          <thead>
            <tr>
              <Th>{t("settings.name")}</Th>
              <Th>{t("settings.value")}</Th>
              <Th>{t("settings.default")}</Th>
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {rows.map((entry) => (
              <tr key={entry.name} className="align-top">
                <Td>
                  <div className="flex items-center gap-2">
                    <code className="font-mono text-xs font-semibold">{entry.name}</code>
                    {entry.overridden ? <Badge tone="info">{t("settings.overridden")}</Badge> : null}
                  </div>
                  {entry.description ? (
                    <p className="mt-1 max-w-md text-xs text-zinc-500">{entry.description}</p>
                  ) : null}
                </Td>
                <Td>
                  <Value value={entry.value} />
                </Td>
                <Td>
                  <Value value={entry.default} />
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </Card>
  );
}

export function SettingsPage() {
  const { t } = useI18n();
  return (
    <>
      <PageHeader title={t("settings.title")} subtitle={t("settings.subtitle")} />
      <div className="space-y-6">
        <TlsCard />
        <section aria-labelledby="config-heading" className="space-y-3">
          <h2 id="config-heading" className="text-sm font-semibold">
            {t("settings.config")}
          </h2>
          <ConfigTable />
        </section>
      </div>
    </>
  );
}

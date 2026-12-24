// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { Table2 } from "lucide-react";
import { useState } from "react";

import type { Schemas } from "../api/client";
import { useActivity } from "../api/queries";
import { ActivityChart, niceBytesCeiling, type Point } from "../components/ActivityChart";
import { Button } from "../components/ui/button";
import { ErrorState } from "../components/ui/states";
import { Card, Table, Td, Th } from "../components/ui/surface";
import { useI18n } from "../i18n";
import type { MessageKey } from "../i18n/en";
import { formatBytes } from "../lib/format";

type Sample = Schemas["ActivitySampleInfo"];

const WINDOW_SECONDS = 3600;

interface Series {
  label: MessageKey;
  value: (sample: Sample, perMinute: number) => number | null;
  format: (value: number, language: string) => string;
  ceiling?: (value: number) => number;
}

const count = (value: number, language: string) =>
  new Intl.NumberFormat(language, { maximumFractionDigits: value < 10 ? 1 : 0 }).format(value);

// Separate measures, separate charts: one unit and one scale each.
const SERIES: Series[] = [
  { label: "activity.connections", value: (s) => s.connections, format: count },
  { label: "activity.requests", value: (s, perMinute) => s.requests * perMinute, format: count },
  { label: "activity.errors", value: (s, perMinute) => s.errors * perMinute, format: count },
  { label: "activity.free", value: (s) => s.free_bytes ?? null, format: formatBytes, ceiling: niceBytesCeiling },
];

export function ActivitySection() {
  const { t, language } = useI18n();
  const activity = useActivity();
  const [asTable, setAsTable] = useState(false);
  const time = (unix: number) =>
    new Intl.DateTimeFormat(language, { hour: "2-digit", minute: "2-digit" }).format(new Date(unix * 1000));

  const samples = activity.data?.samples ?? [];
  const perMinute = 60 / (activity.data?.interval_seconds ?? 60);
  const last = samples.at(-1);

  return (
    <section aria-labelledby="activity-heading" className="mt-6">
      <div className="mb-3 flex items-center justify-between gap-3">
        <div>
          <h2 id="activity-heading" className="text-sm font-semibold">
            {t("activity.title")}
          </h2>
          <p className="text-xs text-zinc-500">
            {t("activity.subtitle", { seconds: activity.data?.interval_seconds ?? 30 })}
          </p>
        </div>
        {samples.length > 1 ? (
          <Button size="sm" variant="ghost" aria-pressed={asTable} onClick={() => setAsTable(!asTable)}>
            <Table2 aria-hidden className="size-4" />
            {t(asTable ? "activity.showCharts" : "activity.showTable")}
          </Button>
        ) : null}
      </div>
      {activity.isError ? (
        <ErrorState error={activity.error} onRetry={() => void activity.refetch()} />
      ) : samples.length < 2 || !last ? (
        <Card className="p-5 text-sm text-zinc-500">
          {activity.isPending ? t("common.loading") : t("activity.collecting")}
        </Card>
      ) : asTable ? (
        <Card>
          <Table label={t("activity.title")}>
            <thead>
              <tr>
                <Th>{t("activity.time")}</Th>
                {SERIES.map((series) => (
                  <Th key={series.label} className="text-right">
                    {t(series.label)}
                  </Th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {[...samples].reverse().map((sample) => (
                <tr key={sample.at}>
                  <Td className="tabular-nums">{time(sample.at)}</Td>
                  {SERIES.map((series) => {
                    const value = series.value(sample, perMinute);
                    return (
                      <Td key={series.label} className="text-right tabular-nums">
                        {value === null ? "—" : series.format(value, language)}
                      </Td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </Table>
        </Card>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {SERIES.map((series) => {
            const points: Point[] = samples.map((sample) => ({ at: sample.at, value: series.value(sample, perMinute) }));
            const now = series.value(last, perMinute);
            return (
              <Card key={series.label} className="p-4">
                <p className="text-sm text-zinc-500">{t(series.label)}</p>
                <p className="mb-2 text-xl font-semibold">{now === null ? "—" : series.format(now, language)}</p>
                <ActivityChart
                  label={t(series.label)}
                  points={points}
                  windowSeconds={WINDOW_SECONDS}
                  formatValue={(value) => series.format(value, language)}
                  formatTime={time}
                  ceiling={series.ceiling}
                />
              </Card>
            );
          })}
        </div>
      )}
    </section>
  );
}

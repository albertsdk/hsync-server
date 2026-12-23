// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { History, RotateCcw } from "lucide-react";
import { useMemo, useState } from "react";

import type { Schemas } from "../api/client";
import { useBucketHistory, useRestoreEntry } from "../api/queries";
import { RelativeTime } from "../components/common";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { Checkbox, Input } from "../components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "../components/ui/states";
import { Badge, Card, Table, Td, Th } from "../components/ui/surface";
import { useToast } from "../components/ui/toast";
import { useI18n } from "../i18n";
import { formatBytes } from "../lib/format";

type Entry = Schemas["HistoryEntryInfo"];

// Rendering thousands of rows helps nobody: the filter narrows them.
const SHOWN = 100;

function RestoreDialog({ bucket, entry, onClose }: { bucket: string; entry: Entry; onClose: () => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const restore = useRestoreEntry(bucket);
  const [overwrite, setOverwrite] = useState(false);
  return (
    <Dialog
      open
      onClose={onClose}
      title={t("history.restoreTitle")}
      description={<code className="break-all font-mono text-xs">{entry.path}</code>}
      onSubmit={() =>
        restore.mutate(
          { entryId: entry.entry_id, overwrite },
          {
            onSuccess: (result) => {
              toast.success(t(result.status === "unchanged" ? "history.toast.unchanged" : "history.toast.restored"));
              onClose();
            },
            onError: (error) =>
              toast.error(error instanceof Error ? error.message : t("common.unexpectedError")),
          },
        )
      }
      footer={
        <>
          <Button onClick={onClose}>{t("common.cancel")}</Button>
          <Button type="submit" variant="primary" loading={restore.isPending}>
            <RotateCcw aria-hidden className="size-4" />
            {t("history.restore")}
          </Button>
        </>
      }
    >
      <p className="text-sm text-zinc-600 dark:text-zinc-400">{t("history.restoreBody")}</p>
      <Checkbox label={t("history.overwrite")} checked={overwrite} onChange={(event) => setOverwrite(event.target.checked)} />
    </Dialog>
  );
}

export function BucketHistory({ bucket }: { bucket: string }) {
  const { t, language } = useI18n();
  const history = useBucketHistory(bucket);
  const [filter, setFilter] = useState("");
  const [target, setTarget] = useState<Entry | null>(null);

  const matches = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    return (history.data?.entries ?? []).filter((entry) => entry.path.toLowerCase().includes(needle));
  }, [history.data, filter]);

  return (
    <Card className="mt-6">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-200 p-4 dark:border-zinc-800">
        <div>
          <h2 className="flex items-center gap-2 text-sm font-semibold">
            <History aria-hidden className="size-4" />
            {t("history.title")}
          </h2>
          <p className="text-xs text-zinc-500">
            {history.data
              ? t("history.summary", {
                  count: history.data.entries.length,
                  size: formatBytes(history.data.storage_bytes, language),
                })
              : t("history.hint")}
          </p>
        </div>
        <Input
          type="search"
          aria-label={t("history.filter")}
          placeholder={t("history.filter")}
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          className="max-w-xs"
        />
      </div>
      {history.isPending ? (
        <LoadingState />
      ) : history.isError ? (
        <ErrorState error={history.error} onRetry={() => void history.refetch()} />
      ) : matches.length === 0 ? (
        <EmptyState message={t(filter.trim() ? "history.noMatch" : "history.empty")} />
      ) : (
        <>
          <Table label={t("history.title")}>
            <thead>
              <tr>
                <Th>{t("history.path")}</Th>
                <Th>{t("history.reason")}</Th>
                <Th>{t("history.size")}</Th>
                <Th>{t("history.recorded")}</Th>
                <Th>
                  <span className="sr-only">{t("common.actions")}</span>
                </Th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {matches.slice(0, SHOWN).map((entry) => (
                <tr key={entry.entry_id}>
                  <Td className="break-all font-mono text-xs">{entry.path}</Td>
                  <Td>
                    <Badge tone={entry.reason === "delete" ? "warning" : "neutral"}>
                      {t(entry.reason === "delete" ? "history.reason.delete" : "history.reason.overwrite")}
                    </Badge>
                  </Td>
                  <Td className="whitespace-nowrap">{formatBytes(entry.size, language)}</Td>
                  <Td className="whitespace-nowrap">
                    <RelativeTime unix={entry.recorded_at} />
                  </Td>
                  <Td className="text-right">
                    <Button size="sm" variant="ghost" aria-label={`${t("history.restore")}: ${entry.path}`} onClick={() => setTarget(entry)}>
                      <RotateCcw aria-hidden className="size-4" />
                      {t("history.restore")}
                    </Button>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
          {matches.length > SHOWN ? (
            <p className="border-t border-zinc-200 p-3 text-center text-xs text-zinc-500 dark:border-zinc-800">
              {t("history.more", { count: matches.length - SHOWN })}
            </p>
          ) : null}
        </>
      )}
      {target ? <RestoreDialog bucket={bucket} entry={target} onClose={() => setTarget(null)} /> : null}
    </Card>
  );
}

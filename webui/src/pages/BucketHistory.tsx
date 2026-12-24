// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { History, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, type Schemas } from "../api/client";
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
import { errorText } from "../lib/errors";

type Entry = Schemas["HistoryEntryInfo"];

function RestoreDialog({ bucket, entry, onClose }: { bucket: string; entry: Entry; onClose: () => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const restore = useRestoreEntry(bucket);
  // An overwritten version's path holds the newer file, so restoring it means
  // replacing that file, whose bytes the server preserves first.
  const [overwrite, setOverwrite] = useState(entry.reason === "overwrite");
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
            onError: (error) => {
              toast.error(errorText(error, t));
              // The path is taken: offer the replacement for the next attempt.
              if (error instanceof ApiError && error.reason === "path_occupied") setOverwrite(true);
            },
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

// Typing a filter waits this long before asking the server again.
const FILTER_DELAY_MS = 300;

function useDebounced(value: string, delayMs: number): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(value), delayMs);
    return () => window.clearTimeout(timer);
  }, [value, delayMs]);
  return settled;
}

/**
 * The bucket's preserved versions, filtered and paged by the server. A bucket
 * missing on disk still shows what it preserved, but nothing can be restored
 * into a directory that is not there.
 */
export function BucketHistory({ bucket, onDisk }: { bucket: string; onDisk: boolean }) {
  const { t, language } = useI18n();
  const [filter, setFilter] = useState("");
  const query = useDebounced(filter.trim(), FILTER_DELAY_MS);
  const history = useBucketHistory(bucket, query);
  const [target, setTarget] = useState<Entry | null>(null);

  const pages = history.data?.pages ?? [];
  const entries = pages.flatMap((page) => page.entries);
  const first = pages[0];

  return (
    <Card className="mt-6">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-200 p-4 dark:border-zinc-800">
        <div>
          <h2 className="flex items-center gap-2 text-sm font-semibold">
            <History aria-hidden className="size-4" />
            {t("history.title")}
          </h2>
          <p className="text-xs text-zinc-500">
            {first
              ? query
                ? t("history.matches", { count: first.total })
                : t("history.summary", { count: first.total, size: formatBytes(first.storage_bytes, language) })
              : t("history.hint")}
          </p>
          {!onDisk ? <p className="mt-1 text-xs text-amber-700 dark:text-amber-400">{t("history.restoreUnavailable")}</p> : null}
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
      ) : entries.length === 0 ? (
        <EmptyState message={t(query ? "history.noMatch" : "history.empty")} />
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
              {entries.map((entry) => (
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
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={!onDisk}
                      title={onDisk ? undefined : t("history.restoreUnavailable")}
                      aria-label={`${t("history.restore")}: ${entry.path}`}
                      onClick={() => setTarget(entry)}
                    >
                      <RotateCcw aria-hidden className="size-4" />
                      {t("history.restore")}
                    </Button>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
          {history.hasNextPage ? (
            <div className="flex justify-center border-t border-zinc-200 p-3 dark:border-zinc-800">
              <Button loading={history.isFetchingNextPage} onClick={() => void history.fetchNextPage()}>
                {t("history.loadMore")}
              </Button>
            </div>
          ) : null}
        </>
      )}
      {target ? <RestoreDialog bucket={bucket} entry={target} onClose={() => setTarget(null)} /> : null}
    </Card>
  );
}

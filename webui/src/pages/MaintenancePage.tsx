// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { Eye, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import type { ReactNode } from "react";

import type { Schemas } from "../api/client";
import { useBuckets, usePrune, usePruneHistory, type PruneTarget } from "../api/queries";
import { ConfirmDialog } from "../components/common";
import { Button } from "../components/ui/button";
import { Field, Input, Select } from "../components/ui/field";
import { Card, PageHeader } from "../components/ui/surface";
import { useToast } from "../components/ui/toast";
import { useI18n } from "../i18n";
import type { MessageKey } from "../i18n/en";
import { formatBytes } from "../lib/format";
import { errorText } from "../lib/errors";

const BYTES_PER_MB = 1024 * 1024; // hsync_common.disk.BYTES_PER_MB, as the CLI's --max-size
const PREVIEW_PATHS = 20;

/** A whole number >= 0 from a field: undefined when empty, NaN when invalid. */
export function wholeNumber(value: string): number | undefined {
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  const parsed = Number(trimmed);
  return Number.isInteger(parsed) && parsed >= 0 ? parsed : Number.NaN;
}

/**
 * A bucket to act on. Conflict copies and backups live in the directory, so
 * those lists skip ghosts; the history store keeps a ghost's versions too.
 */
function BucketSelect({
  value,
  onChange,
  includeGhosts = false,
}: {
  value: string;
  onChange: (bucket: string) => void;
  includeGhosts?: boolean;
}) {
  const { t } = useI18n();
  const buckets = useBuckets();
  return (
    <Field label={t("maintenance.bucket")}>
      {({ id }) => (
        <Select id={id} value={value} onChange={(event) => onChange(event.target.value)}>
          <option value="">{t("maintenance.allBuckets")}</option>
          {(buckets.data ?? [])
            .filter((bucket) => includeGhosts || bucket.on_disk)
            .map((bucket) => (
              <option key={bucket.name} value={bucket.name}>
                {bucket.name}
              </option>
            ))}
        </Select>
      )}
    </Field>
  );
}

function Section({ title, body, children }: { title: string; body: string; children: ReactNode }) {
  return (
    <Card className="p-5">
      <h2 className="text-sm font-semibold">{title}</h2>
      <p className="mt-1 max-w-2xl text-sm text-zinc-600 dark:text-zinc-400">{body}</p>
      <div className="mt-4">{children}</div>
    </Card>
  );
}

const PRUNE_TEXT: Record<PruneTarget, { title: MessageKey; body: MessageKey; confirm: MessageKey }> = {
  // Conflict copies are synced files: their removal is a deletion clients follow.
  conflicts: {
    title: "maintenance.conflicts.title",
    body: "maintenance.conflicts.body",
    confirm: "maintenance.conflicts.confirmBody",
  },
  // Backups never leave the server.
  backups: {
    title: "maintenance.backups.title",
    body: "maintenance.backups.body",
    confirm: "maintenance.backups.confirmBody",
  },
};

/**
 * Preview first, then delete. A preview belongs to the parameters it ran
 * with: changing one discards it, so the delete never runs on criteria the
 * operator has not seen.
 */
function PruneSection({ target }: { target: PruneTarget }) {
  const { t } = useI18n();
  const toast = useToast();
  const prune = usePrune(target);
  const [days, setDays] = useState("30");
  const [bucket, setBucket] = useState("");
  const [preview, setPreview] = useState<Schemas["PruneResult"] | null>(null);
  const [confirming, setConfirming] = useState(false);
  const olderThan = wholeNumber(days);
  const invalid = olderThan === undefined || Number.isNaN(olderThan);
  const fail = (error: unknown) =>
    toast.error(errorText(error, t));

  const request = (dryRun: boolean): Schemas["PruneRequest"] => ({
    older_than_days: olderThan ?? 0,
    bucket: bucket || null,
    dry_run: dryRun,
  });
  // An answer that arrives after a criterion changed is not a preview of it.
  const criteria = useRef(0);
  const runPreview = () => {
    const asked = criteria.current;
    prune.mutate(request(true), {
      onSuccess: (result) => {
        if (criteria.current === asked) setPreview(result);
      },
      onError: fail,
    });
  };
  const edit = (apply: () => void) => {
    criteria.current += 1;
    apply();
    setPreview(null);
  };

  return (
    <Section title={t(PRUNE_TEXT[target].title)} body={t(PRUNE_TEXT[target].body)}>
      <form
        className="grid gap-4 sm:grid-cols-[10rem_16rem_auto] sm:items-end"
        onSubmit={(event) => {
          event.preventDefault();
          if (!invalid) runPreview();
        }}
      >
        <Field label={t("maintenance.olderThanDays")} error={invalid && days.trim() ? t("maintenance.wholeNumber") : null}>
          {({ id, describedBy, invalid: bad }) => (
            <Input
              id={id}
              inputMode="numeric"
              required
              aria-describedby={describedBy}
              aria-invalid={bad || undefined}
              value={days}
              onChange={(event) => edit(() => setDays(event.target.value))}
            />
          )}
        </Field>
        <BucketSelect value={bucket} onChange={(next) => edit(() => setBucket(next))} />
        <div>
          <Button type="submit" disabled={invalid} loading={prune.isPending && !confirming}>
            <Eye aria-hidden className="size-4" />
            {t("maintenance.preview")}
          </Button>
        </div>
      </form>
      {preview ? (
        <div className="mt-4 rounded-md bg-zinc-50 p-4 text-sm dark:bg-zinc-950" aria-live="polite">
          {preview.count === 0 ? (
            <p>{t("maintenance.nothing")}</p>
          ) : (
            <>
              <p className="font-medium">{t("maintenance.wouldDelete", { count: preview.count })}</p>
              <ul className="mt-2 space-y-0.5 font-mono text-xs text-zinc-600 dark:text-zinc-400">
                {preview.paths.slice(0, PREVIEW_PATHS).map((item) => (
                  <li key={`${item.bucket}/${item.path}`} className="break-all">
                    {item.bucket}/{item.path}
                  </li>
                ))}
              </ul>
              {preview.count > PREVIEW_PATHS ? (
                <p className="mt-1 text-xs text-zinc-500">
                  {t("maintenance.andMore", { count: preview.count - PREVIEW_PATHS })}
                </p>
              ) : null}
              <Button variant="danger" className="mt-3" onClick={() => setConfirming(true)}>
                <Trash2 aria-hidden className="size-4" />
                {t("maintenance.deleteCount", { count: preview.count })}
              </Button>
            </>
          )}
        </div>
      ) : null}
      <ConfirmDialog
        open={confirming}
        title={t("maintenance.confirmTitle", { count: preview?.count ?? 0 })}
        body={t(PRUNE_TEXT[target].confirm)}
        confirmLabel={t("common.delete")}
        danger
        pending={prune.isPending}
        onClose={() => setConfirming(false)}
        onConfirm={() =>
          prune.mutate(request(false), {
            onSuccess: (result) => {
              toast.success(t("maintenance.deleted", { count: result.count }));
              setConfirming(false);
              setPreview(null);
            },
            onError: (error) => {
              fail(error);
              setConfirming(false);
            },
          })
        }
      />
    </Section>
  );
}

function HistorySection() {
  const { t, language } = useI18n();
  const toast = useToast();
  const prune = usePruneHistory();
  const [days, setDays] = useState("");
  const [megabytes, setMegabytes] = useState("");
  const [bucket, setBucket] = useState("");
  const [preview, setPreview] = useState<Schemas["HistoryPruneResult"] | null>(null);
  const [confirming, setConfirming] = useState(false);
  const olderThan = wholeNumber(days);
  const maxMb = wholeNumber(megabytes);
  const invalid = Number.isNaN(olderThan) || Number.isNaN(maxMb);
  const fail = (error: unknown) =>
    toast.error(errorText(error, t));

  const request = (dryRun: boolean): Schemas["HistoryPruneRequest"] => ({
    older_than_days: olderThan ?? null,
    max_bytes: maxMb === undefined ? null : maxMb * BYTES_PER_MB,
    bucket: bucket || null,
    dry_run: dryRun,
  });
  // An answer that arrives after a criterion changed is not a preview of it.
  const criteria = useRef(0);
  const runPreview = () => {
    const asked = criteria.current;
    prune.mutate(request(true), {
      onSuccess: (result) => {
        if (criteria.current === asked) setPreview(result);
      },
      onError: fail,
    });
  };
  const edit = (apply: () => void) => {
    criteria.current += 1;
    apply();
    setPreview(null);
  };

  return (
    <Section title={t("maintenance.history.title")} body={t("maintenance.history.body")}>
      <form
        className="grid gap-4 sm:grid-cols-[10rem_10rem_16rem_auto] sm:items-end"
        onSubmit={(event) => {
          event.preventDefault();
          if (!invalid) runPreview();
        }}
      >
        <Field label={t("maintenance.olderThanDays")} error={Number.isNaN(olderThan) ? t("maintenance.wholeNumber") : null}>
          {({ id, describedBy, invalid: bad }) => (
            <Input
              id={id}
              inputMode="numeric"
              placeholder={t("maintenance.policyDefault")}
              aria-describedby={describedBy}
              aria-invalid={bad || undefined}
              value={days}
              onChange={(event) => edit(() => setDays(event.target.value))}
            />
          )}
        </Field>
        <Field label={t("maintenance.maxSizeMb")} error={Number.isNaN(maxMb) ? t("maintenance.wholeNumber") : null}>
          {({ id, describedBy, invalid: bad }) => (
            <Input
              id={id}
              inputMode="numeric"
              placeholder={t("maintenance.policyDefault")}
              aria-describedby={describedBy}
              aria-invalid={bad || undefined}
              value={megabytes}
              onChange={(event) => edit(() => setMegabytes(event.target.value))}
            />
          )}
        </Field>
        <BucketSelect value={bucket} onChange={(next) => edit(() => setBucket(next))} includeGhosts />
        <div>
          <Button type="submit" disabled={invalid} loading={prune.isPending && !confirming}>
            <Eye aria-hidden className="size-4" />
            {t("maintenance.preview")}
          </Button>
        </div>
      </form>
      <p className="mt-2 text-xs text-zinc-500">{t("maintenance.history.hint")}</p>
      {preview ? (
        <div className="mt-4 rounded-md bg-zinc-50 p-4 text-sm dark:bg-zinc-950" aria-live="polite">
          {preview.removed === 0 ? (
            <p>{t("maintenance.history.nothing", { used: formatBytes(preview.storage_bytes, language) })}</p>
          ) : (
            <>
              <p className="font-medium">
                {t("maintenance.history.wouldRemove", {
                  count: preview.removed,
                  freed: formatBytes(preview.freed_bytes, language),
                  used: formatBytes(preview.storage_bytes, language),
                })}
              </p>
              <Button variant="danger" className="mt-3" onClick={() => setConfirming(true)}>
                <Trash2 aria-hidden className="size-4" />
                {t("maintenance.history.removeCount", { count: preview.removed })}
              </Button>
            </>
          )}
        </div>
      ) : null}
      <ConfirmDialog
        open={confirming}
        title={t("maintenance.history.confirmTitle", { count: preview?.removed ?? 0 })}
        body={t("maintenance.history.confirmBody")}
        confirmLabel={t("common.delete")}
        danger
        pending={prune.isPending}
        onClose={() => setConfirming(false)}
        onConfirm={() =>
          prune.mutate(request(false), {
            onSuccess: (result) => {
              toast.success(
                t("maintenance.history.removed", {
                  count: result.removed,
                  freed: formatBytes(result.freed_bytes, language),
                }),
              );
              setConfirming(false);
              setPreview(null);
            },
            onError: (error) => {
              fail(error);
              setConfirming(false);
            },
          })
        }
      />
    </Section>
  );
}

export function MaintenancePage() {
  const { t } = useI18n();
  return (
    <>
      <PageHeader title={t("maintenance.title")} subtitle={t("maintenance.subtitle")} />
      <div className="space-y-6">
        <PruneSection target="conflicts" />
        <PruneSection target="backups" />
        <HistorySection />
      </div>
    </>
  );
}

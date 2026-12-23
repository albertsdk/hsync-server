// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { AlertTriangle, Inbox, LoaderCircle } from "lucide-react";
import type { ReactNode } from "react";

import { useI18n } from "../../i18n";
import { Button } from "./button";

export function Spinner({ className = "size-5" }: { className?: string }) {
  return <LoaderCircle aria-hidden className={`animate-spin ${className}`} />;
}

export function LoadingState() {
  const { t } = useI18n();
  return (
    <div role="status" className="flex items-center gap-2 p-8 text-sm text-zinc-500">
      <Spinner />
      {t("common.loading")}
    </div>
  );
}

export function EmptyState({ message, action }: { message: string; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-3 p-10 text-center text-sm text-zinc-500">
      <Inbox aria-hidden className="size-8 text-zinc-400" />
      <p>{message}</p>
      {action}
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const { t } = useI18n();
  const message = error instanceof Error ? error.message : t("common.unexpectedError");
  return (
    <div
      role="alert"
      className="flex flex-col items-center gap-3 p-10 text-center text-sm text-red-700 dark:text-red-400"
    >
      <AlertTriangle aria-hidden className="size-8" />
      <p>{message}</p>
      {onRetry ? <Button onClick={onRetry}>{t("common.retry")}</Button> : null}
    </div>
  );
}

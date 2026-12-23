// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { ExternalLink, RefreshCw } from "lucide-react";
import { Link } from "react-router";

import { useCheckUpdate, useUpdate } from "../api/queries";
import { RelativeTime } from "../components/common";
import { Button } from "../components/ui/button";
import { ErrorState } from "../components/ui/states";
import { Badge, Card } from "../components/ui/surface";
import { useI18n } from "../i18n";
import { errorText } from "../lib/errors";

const LINK = "text-brand-700 hover:underline dark:text-brand-500";

/** The server's release check (ADR-0068): its last answer and a button to ask again. */
export function UpdateSection() {
  const { t } = useI18n();
  const update = useUpdate();
  const check = useCheckUpdate();

  if (update.isError) {
    return (
      <Card className="mt-6 p-5">
        <ErrorState error={update.error} onRetry={() => void update.refetch()} />
      </Card>
    );
  }
  const info = update.data;

  return (
    <Card className="mt-6 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="flex items-center gap-2 text-sm font-semibold">
          {t("dashboard.update")}
          {info?.update_available ? (
            <Badge tone="warning">{t("dashboard.update.available")}</Badge>
          ) : info?.latest_version ? (
            <Badge tone="success">{t("dashboard.update.current")}</Badge>
          ) : null}
        </h2>
        <Button size="sm" loading={check.isPending} disabled={!info} onClick={() => check.mutate()}>
          {check.isPending ? null : <RefreshCw aria-hidden className="size-4" />}
          {t("dashboard.update.check")}
        </Button>
      </div>
      {info ? (
        <div className="mt-3 space-y-2 text-sm">
          <p role="status">
            {info.update_available && info.latest_version
              ? t("dashboard.update.newer", { latest: info.latest_version, current: info.current_version })
              : info.latest_version
                ? t("dashboard.update.upToDate", { current: info.current_version })
                : info.checked_at == null
                  ? t("dashboard.update.never")
                  : null}
            {info.release_url && info.update_available ? (
              <>
                {" "}
                <a href={info.release_url} target="_blank" rel="noreferrer" className={`inline-flex items-center gap-1 ${LINK}`}>
                  {t("dashboard.update.release")}
                  <ExternalLink aria-hidden className="size-3.5" />
                </a>
              </>
            ) : null}
          </p>
          {info.failed ? <p className="text-amber-800 dark:text-amber-300">{t("dashboard.update.failed")}</p> : null}
          {check.isError ? (
            <p role="alert" className="text-red-700 dark:text-red-400">
              {errorText(check.error, t)}
            </p>
          ) : null}
          <dl className="grid gap-x-3 gap-y-1 text-zinc-500 sm:grid-cols-[auto_1fr]">
            <dt>{t("dashboard.update.checkedAt")}</dt>
            <dd>
              <RelativeTime unix={info.checked_at} />
            </dd>
          </dl>
          <p className="text-xs text-zinc-500">
            {info.automatic ? (
              t("dashboard.update.auto")
            ) : (
              <>
                {t("dashboard.update.manual")}{" "}
                <Link to="/settings/network" className={LINK}>
                  {t("dashboard.update.enable")}
                </Link>
              </>
            )}
          </p>
        </div>
      ) : null}
    </Card>
  );
}

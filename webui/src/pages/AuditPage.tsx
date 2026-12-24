// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import type { Schemas } from "../api/client";
import { useAudit } from "../api/queries";
import { RelativeTime } from "../components/common";
import { Button } from "../components/ui/button";
import { EmptyState, ErrorState, LoadingState } from "../components/ui/states";
import { Badge, Card, PageHeader, Table, Td, Th } from "../components/ui/surface";
import { useI18n } from "../i18n";

type Entry = Schemas["AuditEntry"];

function StatusBadge({ status }: { status: number }) {
  const tone = status < 300 ? "success" : status < 500 ? "warning" : "danger";
  return <Badge tone={tone}>{status}</Badge>;
}

function Actor({ entry }: { entry: Entry }) {
  const { t } = useI18n();
  if (!entry.actor_name) return <span className="text-zinc-500">{t("audit.anonymous")}</span>;
  return (
    <span className="flex items-center gap-2">
      <span className="font-medium">{entry.actor_name}</span>
      {entry.via ? <Badge>{t(entry.via === "session" ? "audit.via.session" : "audit.via.token")}</Badge> : null}
    </span>
  );
}

export function AuditPage() {
  const { t } = useI18n();
  const audit = useAudit();
  const entries = audit.data?.pages.flatMap((page) => page.entries) ?? [];

  return (
    <>
      <PageHeader title={t("audit.title")} subtitle={t("audit.subtitle")} />
      <Card>
        {audit.isPending ? (
          <LoadingState />
        ) : audit.isError ? (
          <ErrorState error={audit.error} onRetry={() => void audit.refetch()} />
        ) : entries.length === 0 ? (
          <EmptyState message={t("audit.empty")} />
        ) : (
          <>
            <Table label={t("audit.title")}>
              <thead>
                <tr>
                  <Th>{t("audit.when")}</Th>
                  <Th>{t("audit.actor")}</Th>
                  <Th>{t("audit.request")}</Th>
                  <Th>{t("audit.status")}</Th>
                  <Th>{t("audit.address")}</Th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                {entries.map((entry) => (
                  <tr key={entry.id}>
                    <Td className="whitespace-nowrap">
                      <RelativeTime unix={entry.at} />
                    </Td>
                    <Td>
                      <Actor entry={entry} />
                    </Td>
                    <Td className="font-mono text-xs">
                      <span className="font-semibold">{entry.method}</span> {entry.path}
                      {entry.detail ? <span className="block text-zinc-500">{entry.detail}</span> : null}
                    </Td>
                    <Td>
                      <StatusBadge status={entry.status} />
                    </Td>
                    <Td className="font-mono text-xs">{entry.address}</Td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <div className="flex justify-center border-t border-zinc-200 p-3 dark:border-zinc-800">
              {audit.hasNextPage ? (
                <Button loading={audit.isFetchingNextPage} onClick={() => void audit.fetchNextPage()}>
                  {t("audit.more")}
                </Button>
              ) : (
                <p className="text-xs text-zinc-500">{t("audit.end")}</p>
              )}
            </div>
          </>
        )}
      </Card>
    </>
  );
}

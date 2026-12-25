// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { Unplug } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router";

import type { Schemas } from "../api/client";
import { useCloseConnection, useConnections } from "../api/queries";
import { ConfirmDialog, RelativeTime } from "../components/common";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "../components/ui/states";
import { Card, PageHeader, Table, Td, Th } from "../components/ui/surface";
import { useToast } from "../components/ui/toast";
import { useI18n } from "../i18n";
import { errorText } from "../lib/errors";

type Connection = Schemas["ConnectionInfo"];

export function ConnectionsPage() {
  const { t } = useI18n();
  const toast = useToast();
  const connections = useConnections();
  const disconnect = useCloseConnection();
  const [filter, setFilter] = useState("");
  const [target, setTarget] = useState<Connection | null>(null);

  const rows = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    return (connections.data ?? [])
      .filter((c) =>
        [c.account_name, c.device_name, c.cid, c.bucket, c.address].some((field) =>
          field.toLowerCase().includes(needle),
        ),
      )
      .sort((a, b) => b.connected_at - a.connected_at);
  }, [connections.data, filter]);

  return (
    <>
      <PageHeader title={t("connections.title")} subtitle={t("connections.subtitle")} />
      <Card>
        <div className="border-b border-zinc-200 p-3 dark:border-zinc-800">
          <Input
            type="search"
            aria-label={t("connections.filter")}
            placeholder={t("connections.filter")}
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            className="max-w-xs"
          />
        </div>
        {connections.isPending ? (
          <LoadingState />
        ) : connections.isError ? (
          <ErrorState error={connections.error} onRetry={() => void connections.refetch()} />
        ) : rows.length === 0 ? (
          <EmptyState message={t("connections.empty")} />
        ) : (
          <Table label={t("connections.title")}>
            <thead>
              <tr>
                <Th>{t("connections.account")}</Th>
                <Th>{t("connections.device")}</Th>
                <Th>{t("connections.bucket")}</Th>
                <Th>{t("connections.address")}</Th>
                <Th>{t("connections.since")}</Th>
                <Th>
                  <span className="sr-only">{t("common.actions")}</span>
                </Th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {rows.map((connection) => (
                <tr key={`${connection.bucket}/${connection.cid}`}>
                  <Td className="font-medium">{connection.account_name}</Td>
                  <Td>
                    {/* Names are not unique: the id tells two equal ones apart and matches the server log. */}
                    <div>{connection.device_name}</div>
                    <div className="font-mono text-xs text-zinc-500 dark:text-zinc-400">{connection.cid}</div>
                  </Td>
                  <Td>
                    <Link
                      to={`/buckets/${encodeURIComponent(connection.bucket)}`}
                      className="text-brand-700 hover:underline dark:text-brand-500"
                    >
                      {connection.bucket}
                    </Link>
                  </Td>
                  <Td className="font-mono text-xs">{connection.address}</Td>
                  <Td>
                    <RelativeTime unix={connection.connected_at} />
                  </Td>
                  <Td className="text-right">
                    <Button
                      size="sm"
                      variant="ghost"
                      aria-label={`${t("connections.disconnect")}: ${connection.account_name}, ${connection.device_name}, ${connection.bucket}`}
                      onClick={() => setTarget(connection)}
                    >
                      <Unplug aria-hidden className="size-4" />
                      {t("connections.disconnect")}
                    </Button>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
      <ConfirmDialog
        open={target !== null}
        title={
          target
            ? t("connections.disconnectTitle", {
                name: `${target.account_name} (${target.device_name})`,
                bucket: target.bucket,
              })
            : ""
        }
        body={t("connections.disconnectBody")}
        confirmLabel={t("connections.disconnect")}
        pending={disconnect.isPending}
        onClose={() => setTarget(null)}
        onConfirm={() =>
          target &&
          disconnect.mutate(
            { bucket: target.bucket, cid: target.cid },
            {
              onSuccess: () => {
                toast.success(t("connections.toast.closed"));
                setTarget(null);
              },
              onError: (error) => {
                // Already gone: the list refresh shows it.
                toast.error(errorText(error, t));
                setTarget(null);
              },
            },
          )
        }
      />
    </>
  );
}

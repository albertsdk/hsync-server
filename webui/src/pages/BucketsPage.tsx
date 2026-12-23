// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { ChevronRight, Plus } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";

import type { Schemas } from "../api/client";
import { useAccounts, useBuckets, useCreateBucket } from "../api/queries";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { Field, Input, Select } from "../components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "../components/ui/states";
import { Badge, Card, PageHeader, Table, Td, Th } from "../components/ui/surface";
import { useToast } from "../components/ui/toast";
import { useI18n } from "../i18n";

type Bucket = Schemas["BucketInventoryItem"];

export function BucketState({ bucket }: { bucket: Bucket }) {
  const { t } = useI18n();
  if (!bucket.on_disk) return <Badge tone="danger">{t("buckets.ghost")}</Badge>;
  if (!bucket.owner) return <Badge tone="warning">{t("buckets.orphan")}</Badge>;
  return <Badge tone="success">{t("buckets.ok")}</Badge>;
}

function CreateBucketDialog({ onClose }: { onClose: () => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const navigate = useNavigate();
  const accounts = useAccounts();
  const create = useCreateBucket();
  const owners = (accounts.data ?? []).filter((a) => a.status === "active");
  const [name, setName] = useState("");
  const [owner, setOwner] = useState("");

  const submit = () => {
    if (!name.trim() || !owner) return;
    create.mutate(
      { bucket: name.trim(), owner },
      {
        onSuccess: (created) => {
          toast.success(t("buckets.toast.created"));
          onClose();
          void navigate(`/buckets/${encodeURIComponent(created.bucket)}`);
        },
        onError: (error) => toast.error(error instanceof Error ? error.message : t("common.unexpectedError")),
      },
    );
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={t("buckets.createTitle")}
      onSubmit={submit}
      footer={
        <>
          <Button onClick={onClose}>{t("common.cancel")}</Button>
          <Button type="submit" variant="primary" loading={create.isPending} disabled={!name.trim() || !owner}>
            {t("common.create")}
          </Button>
        </>
      }
    >
      <Field label={t("buckets.name")}>
        {({ id }) => (
          <Input id={id} required autoComplete="off" value={name} onChange={(event) => setName(event.target.value)} />
        )}
      </Field>
      <Field label={t("buckets.createOwner")} hint={t("buckets.createOwnerHint")}>
        {({ id, describedBy }) => (
          <Select id={id} aria-describedby={describedBy} required value={owner} onChange={(event) => setOwner(event.target.value)}>
            <option value="" disabled>
              —
            </option>
            {owners.map((account) => (
              <option key={account.id} value={account.id}>
                {account.name}
              </option>
            ))}
          </Select>
        )}
      </Field>
    </Dialog>
  );
}

export function BucketsPage() {
  const { t } = useI18n();
  const buckets = useBuckets();
  const [filter, setFilter] = useState("");
  const [creating, setCreating] = useState(false);

  const rows = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    return (buckets.data ?? []).filter((b) => b.name.toLowerCase().includes(needle));
  }, [buckets.data, filter]);

  return (
    <>
      <PageHeader
        title={t("buckets.title")}
        subtitle={t("buckets.subtitle")}
        actions={
          <Button variant="primary" onClick={() => setCreating(true)}>
            <Plus aria-hidden className="size-4" />
            {t("buckets.new")}
          </Button>
        }
      />
      <Card>
        <div className="border-b border-zinc-200 p-3 dark:border-zinc-800">
          <label htmlFor="bucket-filter" className="sr-only">
            {t("buckets.filter")}
          </label>
          <Input
            id="bucket-filter"
            type="search"
            placeholder={t("buckets.filter")}
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            className="max-w-xs"
          />
        </div>
        {buckets.isPending ? (
          <LoadingState />
        ) : buckets.isError ? (
          <ErrorState error={buckets.error} onRetry={() => void buckets.refetch()} />
        ) : rows.length === 0 ? (
          <EmptyState message={t("buckets.empty")} />
        ) : (
          <Table label={t("buckets.title")}>
            <thead>
              <tr>
                <Th>{t("buckets.name")}</Th>
                <Th>{t("buckets.owner")}</Th>
                <Th>{t("buckets.members")}</Th>
                <Th>{t("buckets.state")}</Th>
                <Th>
                  <span className="sr-only">{t("common.actions")}</span>
                </Th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {rows.map((bucket) => (
                <tr key={bucket.name} className="hover:bg-zinc-50 dark:hover:bg-zinc-800/50">
                  <Td className="font-medium">
                    <Link to={`/buckets/${encodeURIComponent(bucket.name)}`} className="hover:underline">
                      {bucket.name}
                    </Link>
                  </Td>
                  <Td>{bucket.owner?.name ?? <span className="text-zinc-500">{t("common.none")}</span>}</Td>
                  <Td>{bucket.members.length}</Td>
                  <Td>
                    <BucketState bucket={bucket} />
                  </Td>
                  <Td className="text-right">
                    <Link
                      to={`/buckets/${encodeURIComponent(bucket.name)}`}
                      aria-label={bucket.name}
                      className="inline-flex text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100"
                    >
                      <ChevronRight aria-hidden className="size-4" />
                    </Link>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
      {creating ? <CreateBucketDialog onClose={() => setCreating(false)} /> : null}
    </>
  );
}

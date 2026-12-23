// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { ArrowLeft, Crown, Trash2, UserMinus, UserPlus } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import type { Schemas } from "../api/client";
import {
  useAccounts,
  useBuckets,
  useDeleteBucket,
  useGrantMember,
  useRevokeMember,
  useSetOwner,
} from "../api/queries";
import { ConfirmDialog } from "../components/common";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { Field, Select } from "../components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "../components/ui/states";
import { Badge, Card, PageHeader, Table, Td, Th } from "../components/ui/surface";
import { useToast } from "../components/ui/toast";
import { useI18n } from "../i18n";
import { BucketHistory } from "./BucketHistory";
import { BucketState } from "./BucketsPage";
import { errorText } from "../lib/errors";

type Member = Schemas["BucketMember"];

type Modal =
  | { kind: "grant" }
  | { kind: "reclaim" }
  | { kind: "revoke"; member: Member }
  | { kind: "owner"; member: Member }
  | { kind: "delete" }
  | null;

/** Pick an active account that is not already in *excluded*. */
function AccountPicker({
  title,
  confirmLabel,
  excluded,
  pending,
  onPick,
  onClose,
}: {
  title: string;
  confirmLabel: string;
  excluded: Set<string>;
  pending: boolean;
  onPick: (accountId: string) => void;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const accounts = useAccounts();
  const choices = (accounts.data ?? []).filter((a) => a.status === "active" && !excluded.has(a.id));
  const [selected, setSelected] = useState("");
  return (
    <Dialog
      open
      onClose={onClose}
      title={title}
      onSubmit={() => selected && onPick(selected)}
      footer={
        <>
          <Button onClick={onClose}>{t("common.cancel")}</Button>
          <Button type="submit" variant="primary" disabled={!selected} loading={pending}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      <Field label={t("bucket.account")}>
        {({ id }) => (
          <Select id={id} required value={selected} onChange={(event) => setSelected(event.target.value)}>
            <option value="" disabled>
              —
            </option>
            {choices.map((account) => (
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

export function BucketDetailPage() {
  const { bucket = "" } = useParams();
  const { t } = useI18n();
  const toast = useToast();
  const navigate = useNavigate();
  const buckets = useBuckets();
  const grant = useGrantMember(bucket);
  const revoke = useRevokeMember(bucket);
  const setOwner = useSetOwner(bucket);
  const remove = useDeleteBucket();
  const [modal, setModal] = useState<Modal>(null);

  const inventory = buckets.data?.find((b) => b.name === bucket);
  const close = () => setModal(null);
  const fail = (error: unknown) =>
    toast.error(errorText(error, t));
  const done = (message: string) => () => {
    toast.success(message);
    close();
  };

  // The inventory holds every bucket's owner and members, ghosts included.
  const owner = inventory?.owner ?? undefined;
  const rows: Member[] = inventory ? [...(owner ? [owner] : []), ...inventory.members] : [];
  const memberIds = new Set(rows.map((m) => m.id));
  // Membership lives with the bucket's directory: a ghost can only be deleted.
  const manageable = inventory?.on_disk === true;

  const back = (
    <Link
      to="/buckets"
      className="mb-4 inline-flex items-center gap-1 text-sm text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-100"
    >
      <ArrowLeft aria-hidden className="size-4" />
      {t("bucket.back")}
    </Link>
  );
  if (buckets.isPending) return <LoadingState />;
  if (buckets.isError) return <ErrorState error={buckets.error} onRetry={() => void buckets.refetch()} />;
  // The inventory is the server's whole list, ghosts and orphans included.
  if (!inventory) {
    return (
      <>
        {back}
        <EmptyState message={t("bucket.notFound", { bucket })} />
      </>
    );
  }

  return (
    <>
      {back}
      <PageHeader title={bucket} actions={<BucketState bucket={inventory} />} />

      <Card>
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-200 p-4 dark:border-zinc-800">
          <div>
            <h2 className="text-sm font-semibold">{t("bucket.members")}</h2>
            <p className="text-xs text-zinc-500">{t("bucket.membersHint")}</p>
          </div>
          <div className="flex gap-2">
            {manageable && !owner ? (
              <Button onClick={() => setModal({ kind: "reclaim" })}>
                <Crown aria-hidden className="size-4" />
                {t("bucket.reclaim")}
              </Button>
            ) : null}
            {manageable ? (
              <Button variant="primary" onClick={() => setModal({ kind: "grant" })}>
                <UserPlus aria-hidden className="size-4" />
                {t("bucket.addMember")}
              </Button>
            ) : null}
          </div>
        </div>
        {rows.length === 0 ? (
          <EmptyState message={t("bucket.noMembers")} />
        ) : (
          <Table label={t("bucket.members")}>
            <thead>
              <tr>
                <Th>{t("accounts.name")}</Th>
                <Th>{t("accounts.role")}</Th>
                <Th>
                  <span className="sr-only">{t("common.actions")}</span>
                </Th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {rows.map((member) => (
                <tr key={member.id}>
                  <Td className="font-medium">{member.name}</Td>
                  <Td>
                    {member.role === "owner" ? (
                      <Badge tone="info">{t("buckets.owner")}</Badge>
                    ) : (
                      <Badge>{t("bucket.role.member")}</Badge>
                    )}
                  </Td>
                  <Td className="text-right">
                    {manageable && member.role !== "owner" ? (
                      <div className="flex justify-end gap-1">
                        <Button size="sm" variant="ghost" onClick={() => setModal({ kind: "owner", member })}>
                          <Crown aria-hidden className="size-4" />
                          {t("bucket.makeOwner")}
                        </Button>
                        <Button size="sm" variant="ghost" onClick={() => setModal({ kind: "revoke", member })}>
                          <UserMinus aria-hidden className="size-4" />
                          {t("bucket.revoke")}
                        </Button>
                      </div>
                    ) : null}
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <BucketHistory bucket={bucket} onDisk={inventory.on_disk} />

      <Card className="mt-6 p-4 ring-red-200 dark:ring-red-900">
        <h2 className="text-sm font-semibold text-red-700 dark:text-red-400">{t("bucket.dangerZone")}</h2>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
          <p className="max-w-xl text-sm text-zinc-600 dark:text-zinc-400">{t("bucket.deleteBody")}</p>
          <Button variant="danger" onClick={() => setModal({ kind: "delete" })}>
            <Trash2 aria-hidden className="size-4" />
            {t("bucket.delete")}
          </Button>
        </div>
      </Card>

      {modal?.kind === "grant" ? (
        <AccountPicker
          title={t("bucket.addMemberTitle", { bucket })}
          confirmLabel={t("bucket.addMember")}
          excluded={memberIds}
          pending={grant.isPending}
          onClose={close}
          onPick={(id) => grant.mutate(id, { onSuccess: done(t("bucket.toast.memberAdded")), onError: fail })}
        />
      ) : null}
      {modal?.kind === "reclaim" ? (
        <AccountPicker
          title={t("bucket.reclaimTitle", { bucket })}
          confirmLabel={t("bucket.reclaim")}
          excluded={new Set()}
          pending={setOwner.isPending}
          onClose={close}
          onPick={(id) => setOwner.mutate(id, { onSuccess: done(t("bucket.toast.ownerChanged")), onError: fail })}
        />
      ) : null}
      <ConfirmDialog
        open={modal?.kind === "revoke"}
        title={modal?.kind === "revoke" ? t("bucket.revokeTitle", { name: modal.member.name, bucket }) : ""}
        body={t("bucket.revokeBody")}
        confirmLabel={t("bucket.revoke")}
        danger
        pending={revoke.isPending}
        onClose={close}
        onConfirm={() =>
          modal?.kind === "revoke" &&
          revoke.mutate(modal.member.id, { onSuccess: done(t("bucket.toast.memberRemoved")), onError: fail })
        }
      />
      <ConfirmDialog
        open={modal?.kind === "owner"}
        title={modal?.kind === "owner" ? t("bucket.ownerTitle", { name: modal.member.name, bucket }) : ""}
        body={t("bucket.ownerBody")}
        confirmLabel={t("bucket.makeOwner")}
        pending={setOwner.isPending}
        onClose={close}
        onConfirm={() =>
          modal?.kind === "owner" &&
          setOwner.mutate(modal.member.id, { onSuccess: done(t("bucket.toast.ownerChanged")), onError: fail })
        }
      />
      <ConfirmDialog
        open={modal?.kind === "delete"}
        title={t("bucket.deleteTitle", { bucket })}
        body={t("bucket.deleteBody")}
        confirmLabel={t("bucket.delete")}
        danger
        typedConfirmation={bucket}
        pending={remove.isPending}
        onClose={close}
        onConfirm={() =>
          remove.mutate(bucket, {
            onSuccess: () => {
              toast.success(t("bucket.toast.deleted"));
              close();
              void navigate("/buckets");
            },
            onError: fail,
          })
        }
      />
    </>
  );
}

// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { CalendarClock, KeyRound, Plus, Power, PowerOff, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";

import type { Schemas } from "../api/client";
import {
  useAccounts,
  useCreateAccount,
  useDeleteAccount,
  useRotateKey,
  useSetAccountEnabled,
  useSetExpiry,
} from "../api/queries";
import { useSignedIn } from "../auth/session";
import { ConfirmDialog, RelativeTime, TokenReveal } from "../components/common";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { Checkbox, Field, Input, Select } from "../components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "../components/ui/states";
import { Badge, Card, PageHeader, Table, Td, Th } from "../components/ui/surface";
import { useToast } from "../components/ui/toast";
import { useI18n } from "../i18n";

type Account = Schemas["AccountInfo"];

type Modal =
  | { kind: "create" }
  | { kind: "rotate"; account: Account }
  | { kind: "expiry"; account: Account }
  | { kind: "disable"; account: Account }
  | { kind: "delete"; account: Account }
  | { kind: "token"; title: string; token: string }
  | null;

/** A positive whole number from a form field, or undefined when left empty. */
function optionalPositive(value: string): number | undefined {
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  const parsed = Number(trimmed);
  return Number.isInteger(parsed) && parsed >= 1 ? parsed : Number.NaN;
}

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

function CreateAccountDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (a: Schemas["CreatedAccount"]) => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const create = useCreateAccount();
  const [name, setName] = useState("");
  const [role, setRole] = useState<"client" | "admin">("client");
  const [days, setDays] = useState("");
  const validDays = optionalPositive(days);
  const invalidDays = Number.isNaN(validDays);

  const submit = () => {
    if (invalidDays || !name.trim()) return;
    create.mutate(
      { name: name.trim(), role, valid_days: validDays ?? null },
      {
        onSuccess: (created) => onCreated(created),
        onError: (error) => toast.error(errorMessage(error, t("common.unexpectedError"))),
      },
    );
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={t("accounts.createTitle")}
      onSubmit={submit}
      footer={
        <>
          <Button onClick={onClose}>{t("common.cancel")}</Button>
          <Button type="submit" variant="primary" loading={create.isPending} disabled={!name.trim() || invalidDays}>
            {t("common.create")}
          </Button>
        </>
      }
    >
      <Field label={t("accounts.name")} hint={t("accounts.createHint")}>
        {({ id, describedBy }) => (
          <Input
            id={id}
            aria-describedby={describedBy}
            required
            maxLength={64}
            pattern="[A-Za-z0-9][A-Za-z0-9._\-]*"
            autoComplete="off"
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        )}
      </Field>
      <Field label={t("accounts.role")}>
        {({ id }) => (
          <Select id={id} value={role} onChange={(event) => setRole(event.target.value as "client" | "admin")}>
            <option value="client">{t("accounts.role.client")}</option>
            <option value="admin">{t("accounts.role.admin")}</option>
          </Select>
        )}
      </Field>
      <Field
        label={t("accounts.validDays")}
        hint={t("accounts.validDaysHint")}
        error={invalidDays ? t("accounts.validDaysHint") : null}
      >
        {({ id, describedBy, invalid }) => (
          <Input
            id={id}
            inputMode="numeric"
            aria-describedby={describedBy}
            aria-invalid={invalid || undefined}
            value={days}
            onChange={(event) => setDays(event.target.value)}
          />
        )}
      </Field>
    </Dialog>
  );
}

function RotateDialog({ account, onClose, onRotated }: { account: Account; onClose: () => void; onRotated: (token: string) => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const rotate = useRotateKey();
  const [grace, setGrace] = useState("");
  const graceSeconds = optionalPositive(grace);
  const invalid = Number.isNaN(graceSeconds);
  const submit = () => {
    if (invalid) return;
    rotate.mutate(
      { id: account.id, body: { grace_seconds: graceSeconds ?? null } },
      {
        onSuccess: (result) => onRotated(result.token),
        onError: (error) => toast.error(errorMessage(error, t("common.unexpectedError"))),
      },
    );
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t("accounts.rotateTitle", { name: account.name })}
      description={t("accounts.rotateBody")}
      onSubmit={submit}
      footer={
        <>
          <Button onClick={onClose}>{t("common.cancel")}</Button>
          <Button type="submit" variant="primary" loading={rotate.isPending} disabled={invalid}>
            {t("accounts.rotate")}
          </Button>
        </>
      }
    >
      <Field label={t("accounts.graceSeconds")} hint={t("accounts.graceHint")}>
        {({ id, describedBy }) => (
          <Input
            id={id}
            inputMode="numeric"
            aria-describedby={describedBy}
            aria-invalid={invalid || undefined}
            value={grace}
            onChange={(event) => setGrace(event.target.value)}
          />
        )}
      </Field>
    </Dialog>
  );
}

function ExpiryDialog({ account, onClose }: { account: Account; onClose: () => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const setExpiry = useSetExpiry();
  const [never, setNever] = useState(account.key_expires_at == null);
  const [days, setDays] = useState("");
  const validDays = optionalPositive(days);
  const invalid = !never && (validDays === undefined || Number.isNaN(validDays));
  const submit = () => {
    if (invalid) return;
    setExpiry.mutate(
      { id: account.id, body: never ? { none: true } : { valid_days: validDays ?? null } },
      {
        onSuccess: () => {
          toast.success(t("accounts.toast.expiry"));
          onClose();
        },
        onError: (error) => toast.error(errorMessage(error, t("common.unexpectedError"))),
      },
    );
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t("accounts.expiryTitle", { name: account.name })}
      onSubmit={submit}
      footer={
        <>
          <Button onClick={onClose}>{t("common.cancel")}</Button>
          <Button type="submit" variant="primary" loading={setExpiry.isPending} disabled={invalid}>
            {t("common.save")}
          </Button>
        </>
      }
    >
      <Checkbox label={t("accounts.expiryNone")} checked={never} onChange={(event) => setNever(event.target.checked)} />
      {!never ? (
        <Field label={t("accounts.validDays")}>
          {({ id }) => (
            <Input id={id} inputMode="numeric" required value={days} onChange={(event) => setDays(event.target.value)} />
          )}
        </Field>
      ) : null}
    </Dialog>
  );
}

function StatusBadge({ account }: { account: Account }) {
  const { t } = useI18n();
  if (account.status !== "active") return <Badge tone="neutral">{t("accounts.status.disabled")}</Badge>;
  if (account.key_expires_at != null && account.key_expires_at * 1000 < Date.now()) {
    return <Badge tone="danger">{t("accounts.expired")}</Badge>;
  }
  return <Badge tone="success">{t("accounts.status.active")}</Badge>;
}

export function AccountsPage() {
  const { t } = useI18n();
  const toast = useToast();
  const session = useSignedIn();
  const accounts = useAccounts();
  const setEnabled = useSetAccountEnabled();
  const remove = useDeleteAccount();
  // ?q= pre-fills the filter: the command palette links accounts that way.
  const [searchParams] = useSearchParams();
  const linked = searchParams.get("q") ?? "";
  const [filter, setFilter] = useState(linked);
  useEffect(() => setFilter(linked), [linked]);
  const [modal, setModal] = useState<Modal>(null);
  const [cascade, setCascade] = useState(false);

  const rows = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    return (accounts.data ?? [])
      .filter((a) => a.name.toLowerCase().includes(needle))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [accounts.data, filter]);

  const close = () => {
    setModal(null);
    setCascade(false);
  };
  const fail = (error: unknown) => toast.error(errorMessage(error, t("common.unexpectedError")));

  const enable = (account: Account) =>
    setEnabled.mutate(
      { id: account.id, enabled: true },
      { onSuccess: () => toast.success(t("accounts.toast.enabled")), onError: fail },
    );

  return (
    <>
      <PageHeader
        title={t("accounts.title")}
        subtitle={t("accounts.subtitle")}
        actions={
          <Button variant="primary" onClick={() => setModal({ kind: "create" })}>
            <Plus aria-hidden className="size-4" />
            {t("accounts.new")}
          </Button>
        }
      />
      <Card>
        <div className="border-b border-zinc-200 p-3 dark:border-zinc-800">
          <label htmlFor="account-filter" className="sr-only">
            {t("accounts.filter")}
          </label>
          <Input
            id="account-filter"
            type="search"
            placeholder={t("accounts.filter")}
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            className="max-w-xs"
          />
        </div>
        {accounts.isPending ? (
          <LoadingState />
        ) : accounts.isError ? (
          <ErrorState error={accounts.error} onRetry={() => void accounts.refetch()} />
        ) : rows.length === 0 ? (
          <EmptyState message={t("accounts.empty")} />
        ) : (
          <Table label={t("accounts.title")}>
            <thead>
              <tr>
                <Th>{t("accounts.name")}</Th>
                <Th>{t("accounts.role")}</Th>
                <Th>{t("accounts.status")}</Th>
                <Th>{t("accounts.keyPrefix")}</Th>
                <Th>{t("accounts.expires")}</Th>
                <Th>{t("accounts.lastUsed")}</Th>
                <Th className="text-right">
                  <span className="sr-only">{t("common.actions")}</span>
                </Th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {rows.map((account) => {
                const self = account.id === session.account_id;
                // Rotating, disabling or deleting the signed-in account ends this
                // session at once (a rotated token would be lost with it).
                const selfHint = self ? t("accounts.selfAction") : undefined;
                return (
                  <tr key={account.id}>
                    <Td className="font-medium">
                      {account.name} {self ? <Badge tone="info">{t("accounts.you")}</Badge> : null}
                    </Td>
                    <Td>{t(account.role === "admin" ? "accounts.role.admin" : "accounts.role.client")}</Td>
                    <Td>
                      <StatusBadge account={account} />
                    </Td>
                    <Td className="font-mono text-xs text-zinc-500">
                      {account.key_prefix}… · v{account.key_generation}
                    </Td>
                    <Td>
                      <RelativeTime unix={account.key_expires_at} />
                    </Td>
                    <Td>
                      <RelativeTime unix={account.last_used_at} />
                    </Td>
                    <Td className="text-right">
                      <div className="flex justify-end gap-1">
                        <Button size="sm" variant="ghost" disabled={self} title={selfHint ?? t("accounts.rotate")} aria-label={`${t("accounts.rotate")}: ${account.name}`} onClick={() => setModal({ kind: "rotate", account })}>
                          <KeyRound aria-hidden className="size-4" />
                        </Button>
                        <Button size="sm" variant="ghost" title={t("accounts.setExpiry")} aria-label={`${t("accounts.setExpiry")}: ${account.name}`} onClick={() => setModal({ kind: "expiry", account })}>
                          <CalendarClock aria-hidden className="size-4" />
                        </Button>
                        {account.status === "active" ? (
                          <Button size="sm" variant="ghost" disabled={self} title={selfHint ?? t("accounts.disable")} aria-label={`${t("accounts.disable")}: ${account.name}`} onClick={() => setModal({ kind: "disable", account })}>
                            <PowerOff aria-hidden className="size-4" />
                          </Button>
                        ) : (
                          <Button size="sm" variant="ghost" title={t("accounts.enable")} aria-label={`${t("accounts.enable")}: ${account.name}`} onClick={() => enable(account)}>
                            <Power aria-hidden className="size-4" />
                          </Button>
                        )}
                        <Button size="sm" variant="ghost" disabled={self} title={selfHint ?? t("common.delete")} aria-label={`${t("common.delete")}: ${account.name}`} onClick={() => setModal({ kind: "delete", account })}>
                          <Trash2 aria-hidden className="size-4 text-red-600" />
                        </Button>
                      </div>
                    </Td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
        )}
      </Card>

      {modal?.kind === "create" ? (
        <CreateAccountDialog
          onClose={close}
          onCreated={(created) => {
            toast.success(t("accounts.toast.created"));
            setModal({ kind: "token", title: t("accounts.created.title", { name: created.name }), token: created.token });
          }}
        />
      ) : null}
      {modal?.kind === "rotate" ? (
        <RotateDialog
          account={modal.account}
          onClose={close}
          onRotated={(token) =>
            setModal({ kind: "token", title: t("accounts.rotated.title", { name: modal.account.name }), token })
          }
        />
      ) : null}
      {modal?.kind === "expiry" ? <ExpiryDialog account={modal.account} onClose={close} /> : null}
      {modal?.kind === "token" ? <TokenReveal open title={modal.title} token={modal.token} onClose={close} /> : null}
      <ConfirmDialog
        open={modal?.kind === "disable"}
        title={modal?.kind === "disable" ? t("accounts.disableTitle", { name: modal.account.name }) : ""}
        body={t("accounts.disableBody")}
        confirmLabel={t("accounts.disable")}
        danger
        pending={setEnabled.isPending}
        onClose={close}
        onConfirm={() =>
          modal?.kind === "disable" &&
          setEnabled.mutate(
            { id: modal.account.id, enabled: false },
            {
              onSuccess: () => {
                toast.success(t("accounts.toast.disabled"));
                close();
              },
              onError: fail,
            },
          )
        }
      />
      <ConfirmDialog
        open={modal?.kind === "delete"}
        title={modal?.kind === "delete" ? t("accounts.deleteTitle", { name: modal.account.name }) : ""}
        body={t("accounts.deleteBody")}
        confirmLabel={t("common.delete")}
        danger
        typedConfirmation={modal?.kind === "delete" ? modal.account.name : undefined}
        pending={remove.isPending}
        onClose={close}
        onConfirm={() =>
          modal?.kind === "delete" &&
          remove.mutate(
            { id: modal.account.id, cascade },
            {
              onSuccess: () => {
                toast.success(t("accounts.toast.deleted"));
                close();
              },
              onError: fail,
            },
          )
        }
      >
        <Checkbox label={t("accounts.deleteCascade")} checked={cascade} onChange={(event) => setCascade(event.target.checked)} />
      </ConfirmDialog>
    </>
  );
}

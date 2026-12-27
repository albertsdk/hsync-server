// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { CalendarClock, KeyRound, Plus, Power, PowerOff, Trash2, UserCog } from "lucide-react";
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
  useSetRole,
} from "../api/queries";
import { useSignedIn } from "../auth/session";
import { ConfirmDialog, RelativeTime, RichText, TokenReveal } from "../components/common";
import { ExpiryField, expiryBody, expiryError, expiryOf, type Expiry } from "../components/ExpiryField";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { Checkbox, Field, Input, Select } from "../components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "../components/ui/states";
import { Badge, Card, PageHeader, Table, Td, Th } from "../components/ui/surface";
import { useToast } from "../components/ui/toast";
import { useI18n } from "../i18n";
import { BUILTIN_ADMIN_ID, keyExpired, MAX_GRACE_SECONDS } from "../lib/accounts";
import { errorText } from "../lib/errors";

type Account = Schemas["AccountInfo"];
type Role = Schemas["SetRoleRequest"]["role"];

type Modal =
  | { kind: "create" }
  | { kind: "rotate"; account: Account }
  | { kind: "expiry"; account: Account }
  | { kind: "role"; account: Account }
  | { kind: "disable"; account: Account }
  | { kind: "delete"; account: Account }
  | { kind: "token"; title: string; token: string }
  | null;

/** A grace period in seconds from its field: undefined when left empty, NaN when invalid. */
function graceOf(value: string): number | undefined {
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  const parsed = Number(trimmed);
  return Number.isInteger(parsed) && parsed >= 1 && parsed <= MAX_GRACE_SECONDS ? parsed : Number.NaN;
}

function CreateAccountDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (a: Schemas["CreatedAccount"]) => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const create = useCreateAccount();
  const [name, setName] = useState("");
  const [role, setRole] = useState<"client" | "admin">("client");
  const [expiry, setExpiry] = useState<Expiry>(expiryOf(null));
  const invalid = !name.trim() || expiryError(expiry) !== null;

  const submit = () => {
    if (invalid) return;
    create.mutate(
      { name: name.trim(), role, ...expiryBody(expiry) },
      {
        onSuccess: (created) => onCreated(created),
        onError: (error) => toast.error(errorText(error, t)),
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
          <Button type="submit" variant="primary" loading={create.isPending} disabled={invalid}>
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
      <RoleSelect value={role} onChange={setRole} />
      <ExpiryField value={expiry} onChange={setExpiry} />
    </Dialog>
  );
}

function RoleSelect({ value, onChange }: { value: Role; onChange: (role: Role) => void }) {
  const { t } = useI18n();
  return (
    <Field label={t("accounts.role")}>
      {({ id }) => (
        <Select id={id} value={value} onChange={(event) => onChange(event.target.value as Role)}>
          <option value="client">{t("accounts.role.client")}</option>
          <option value="admin">{t("accounts.role.admin")}</option>
        </Select>
      )}
    </Field>
  );
}

function RoleDialog({ account, onClose }: { account: Account; onClose: () => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const setRole = useSetRole();
  const [role, setChosen] = useState<Role>(account.role === "admin" ? "admin" : "client");
  const submit = () =>
    setRole.mutate(
      { id: account.id, role },
      {
        onSuccess: () => {
          toast.success(t("accounts.toast.role"));
          onClose();
        },
        onError: (error) => toast.error(errorText(error, t)),
      },
    );
  return (
    <Dialog
      open
      onClose={onClose}
      title={t("accounts.roleTitle", { name: account.name })}
      description={t("accounts.roleBody")}
      onSubmit={submit}
      footer={
        <>
          <Button onClick={onClose}>{t("common.cancel")}</Button>
          <Button type="submit" variant="primary" loading={setRole.isPending} disabled={role === account.role}>
            {t("common.save")}
          </Button>
        </>
      }
    >
      <RoleSelect value={role} onChange={setChosen} />
    </Dialog>
  );
}

function RotateDialog({ account, onClose, onRotated }: { account: Account; onClose: () => void; onRotated: (token: string) => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const rotate = useRotateKey();
  const [grace, setGrace] = useState("");
  // The new key keeps the current expiry, to the second: rotating is not a way
  // to lift or move an expiry by accident.
  const [expiry, setExpiry] = useState<Expiry>(expiryOf(account.key_expires_at));
  const graceSeconds = graceOf(grace);
  const invalidGrace = Number.isNaN(graceSeconds);
  const invalid = invalidGrace || expiryError(expiry) !== null;
  const submit = () => {
    if (invalid) return;
    rotate.mutate(
      { id: account.id, body: { grace_seconds: graceSeconds ?? null, ...expiryBody(expiry) } },
      {
        onSuccess: (result) => onRotated(result.token),
        onError: (error) => toast.error(errorText(error, t)),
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
      {account.id === BUILTIN_ADMIN_ID ? (
        <p className="rounded-md bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">
          <RichText text={t("accounts.rotateBuiltinWarning")} />
        </p>
      ) : null}
      <Field
        label={t("accounts.graceSeconds")}
        hint={t("accounts.graceHint")}
        error={invalidGrace ? t("accounts.graceInvalid", { max: MAX_GRACE_SECONDS }) : null}
      >
        {({ id, describedBy, invalid: bad }) => (
          <Input
            id={id}
            inputMode="numeric"
            aria-describedby={describedBy}
            aria-invalid={bad || undefined}
            value={grace}
            onChange={(event) => setGrace(event.target.value)}
          />
        )}
      </Field>
      <ExpiryField value={expiry} onChange={setExpiry} />
    </Dialog>
  );
}

function ExpiryDialog({ account, onClose }: { account: Account; onClose: () => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const setExpiry = useSetExpiry();
  const [expiry, setValue] = useState<Expiry>(expiryOf(account.key_expires_at));
  // Keeping the expiry, or "never" on a key that has none, changes nothing.
  const unchanged = expiry.mode === "keep" || (expiry.mode === "never" && account.key_expires_at == null);
  const invalid = unchanged || expiryError(expiry) !== null;
  const submit = () => {
    if (invalid) return;
    setExpiry.mutate(
      { id: account.id, body: expiry.mode === "never" ? { none: true } : expiryBody(expiry) },
      {
        onSuccess: () => {
          toast.success(t("accounts.toast.expiry"));
          onClose();
        },
        onError: (error) => toast.error(errorText(error, t)),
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
      <ExpiryField value={expiry} onChange={setValue} />
    </Dialog>
  );
}

function StatusBadge({ account }: { account: Account }) {
  const { t } = useI18n();
  if (account.status !== "active") return <Badge tone="neutral">{t("accounts.status.disabled")}</Badge>;
  if (keyExpired(account)) {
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
  const fail = (error: unknown) => toast.error(errorText(error, t));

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
                const builtin = account.id === BUILTIN_ADMIN_ID;
                // Rotating, disabling, demoting or deleting the signed-in account
                // ends this session at once (a rotated token would be lost with it).
                const selfHint = self ? t("accounts.selfAction") : undefined;
                // The built-in admin is what the store is recognised by.
                const keepHint = selfHint ?? (builtin ? t("accounts.builtinHint") : undefined);
                return (
                  <tr key={account.id}>
                    <Td className="font-medium">
                      {account.name} {self ? <Badge tone="info">{t("accounts.you")}</Badge> : null}{" "}
                      {builtin ? <Badge>{t("accounts.builtin")}</Badge> : null}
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
                        <Button size="sm" variant="ghost" disabled={keepHint !== undefined} title={keepHint ?? t("accounts.changeRole")} aria-label={`${t("accounts.changeRole")}: ${account.name}`} onClick={() => setModal({ kind: "role", account })}>
                          <UserCog aria-hidden className="size-4" />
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
                        <Button size="sm" variant="ghost" disabled={keepHint !== undefined} title={keepHint ?? t("common.delete")} aria-label={`${t("common.delete")}: ${account.name}`} onClick={() => setModal({ kind: "delete", account })}>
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
      {modal?.kind === "role" ? <RoleDialog account={modal.account} onClose={close} /> : null}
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

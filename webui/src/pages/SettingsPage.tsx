// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { useQueryClient } from "@tanstack/react-query";
import { Check, Copy, Lock, RotateCcw, TriangleAlert, Undo2, Variable, type LucideIcon } from "lucide-react";
import { useEffect, useId, useMemo, useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router";

import { ApiError, type Schemas } from "../api/client";
import { useConfig, useOverview, useUpdateConfig } from "../api/queries";
import { RelativeTime, RichText, useCopy } from "../components/common";
import { Button } from "../components/ui/button";
import { Checkbox, Input, Select } from "../components/ui/field";
import { EmptyState, ErrorState, LoadingState } from "../components/ui/states";
import { Badge, Card, PageHeader } from "../components/ui/surface";
import { SETTINGS_SECTIONS } from "../components/nav";
import { useToast } from "../components/ui/toast";
import { useI18n } from "../i18n";
import { en, type MessageKey } from "../i18n/en";
import { formatBytes } from "../lib/format";
import { DRAFT_KEY } from "../lib/settingsDraft";
import { errorText } from "../lib/errors";

type Entry = Schemas["ConfigEntry"];
type Group = Entry["group"];

const GROUPS: readonly Group[] = SETTINGS_SECTIONS;

/** Byte multiples offered next to a size, binary as the server's sizes are. */
export const BYTE_UNITS = [
  { label: "B", factor: 1 },
  { label: "KB", factor: 1024 },
  { label: "MB", factor: 1024 ** 2 },
  { label: "GB", factor: 1024 ** 3 },
  { label: "TB", factor: 1024 ** 4 },
] as const;

/** An unsaved change: a new input, or the default restored. */
export type Edit = { reset: true } | { reset?: false; input: string | boolean; factor: number };
type TypedEdit = Exclude<Edit, { reset: true }>;
type Draft = Record<string, Edit>;

/** A setting's value as the env-file would spell it; null reads as unset. */
export function formatSetting(value: unknown): string | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

/** A byte count in the largest unit that divides it exactly. */
export function splitBytes(bytes: number): { input: string; factor: number } {
  if (bytes === 0) return { input: "0", factor: 1024 ** 2 };
  const unit = [...BYTE_UNITS].reverse().find(({ factor }) => bytes % factor === 0) ?? BYTE_UNITS[0];
  return { input: String(bytes / unit.factor), factor: unit.factor };
}

/** The edit that shows *value* in the entry's control. */
export function editOf(entry: Entry, value: unknown): TypedEdit {
  if (entry.kind === "boolean") return { input: Boolean(value), factor: 1 };
  if (entry.kind === "bytes") return splitBytes(typeof value === "number" ? value : 0);
  return { input: formatSetting(value) ?? "", factor: 1 };
}

/**
 * The value to send for *edit*: null restores the default. A number that does
 * not parse is sent as typed, so the server's message explains it.
 */
export function toPayload(entry: Entry, edit: Edit): unknown {
  if (edit.reset) return null;
  if (typeof edit.input === "boolean") return edit.input;
  const text = edit.input.trim();
  if (entry.kind === "bytes" || entry.kind === "integer" || entry.kind === "number") {
    const number = Number(text);
    if (text === "" || !Number.isFinite(number)) return text;
    return entry.kind === "bytes" ? Math.round(number * edit.factor) : number;
  }
  return text;
}

/** Whether *edit* changes nothing, so it is no edit at all. */
function isNoop(entry: Entry, edit: Edit): boolean {
  if (edit.reset) return entry.source !== "console";
  return toPayload(entry, edit) === entry.value;
}

function useDraft() {
  const client = useQueryClient();
  const [draft, setDraft] = useState<Draft>(() => client.getQueryData<Draft>(DRAFT_KEY) ?? {});
  useEffect(() => {
    client.setQueryDefaults(DRAFT_KEY, { gcTime: Number.POSITIVE_INFINITY });
    client.setQueryData(DRAFT_KEY, draft);
  }, [client, draft]);
  return [draft, setDraft] as const;
}

interface ValueWords {
  unset: string;
  on: string;
  off: string;
}

function shownValue(entry: Entry, value: unknown, language: string, words: ValueWords): string {
  if (typeof value === "boolean") return value ? words.on : words.off;
  if (entry.kind === "bytes" && typeof value === "number") {
    return value === 0 ? "0" : formatBytes(value, language);
  }
  return formatSetting(value) ?? words.unset;
}

function CopyButton({ text }: { text: string }) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);
  const copy = useCopy(text, () => setCopied(true));
  return (
    <Button size="sm" aria-live="polite" onClick={copy}>
      {copied ? <Check aria-hidden className="size-4" /> : <Copy aria-hidden className="size-4" />}
      {copied ? t("common.copied") : t("common.copy")}
    </Button>
  );
}

function TlsCard() {
  const { t } = useI18n();
  const overview = useOverview();
  if (overview.isPending) return <LoadingState />;
  if (overview.isError) return <ErrorState error={overview.error} onRetry={() => void overview.refetch()} />;
  const tls = overview.data.tls;
  return (
    <div className="p-4">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-sm font-medium">{t("settings.tls")}</h3>
        <Badge tone={tls.enabled ? "success" : "warning"}>
          {t(tls.enabled ? "dashboard.tlsOn" : "dashboard.tlsOff")}
        </Badge>
      </div>
      {tls.enabled ? (
        <dl className="mt-3 grid gap-3 text-sm sm:grid-cols-[auto_1fr]">
          <dt className="text-zinc-500">{t("dashboard.fingerprint")}</dt>
          <dd className="flex flex-wrap items-center gap-2">
            <code className="break-all font-mono text-xs">{tls.fingerprint ?? "—"}</code>
            {tls.fingerprint ? <CopyButton text={tls.fingerprint} /> : null}
          </dd>
          <dt className="text-zinc-500">{t("dashboard.certificateExpiry")}</dt>
          <dd>
            <RelativeTime unix={tls.not_valid_after} />
          </dd>
        </dl>
      ) : (
        <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">{t("dashboard.alert.tlsOff")}</p>
      )}
      <p className="mt-3 text-xs text-zinc-500">
        <RichText text={t("settings.tlsHint")} />
      </p>
    </div>
  );
}

const SWITCH =
  "relative h-6 w-11 shrink-0 cursor-pointer appearance-none rounded-full bg-zinc-300 transition-colors " +
  "before:absolute before:left-0.5 before:top-0.5 before:size-5 before:rounded-full before:bg-white " +
  "before:shadow before:transition-transform checked:bg-brand-600 checked:before:translate-x-5 " +
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-600 " +
  "disabled:cursor-not-allowed disabled:opacity-50 dark:bg-zinc-700";

function Control({
  entry,
  edit,
  id,
  describedBy,
  invalid,
  onChange,
}: {
  entry: Entry;
  edit: TypedEdit;
  id: string;
  describedBy: string;
  invalid: boolean;
  onChange: (edit: TypedEdit) => void;
}) {
  const { t } = useI18n();
  const common = { id, "aria-describedby": describedBy, "aria-invalid": invalid || undefined };
  switch (entry.kind) {
    case "boolean":
      return (
        <span className="inline-flex items-center gap-3 text-sm">
          <input
            {...common}
            type="checkbox"
            role="switch"
            className={SWITCH}
            checked={edit.input === true}
            onChange={(event) => onChange({ input: event.target.checked, factor: 1 })}
          />
          <span aria-hidden>{t(edit.input === true ? "settings.on" : "settings.off")}</span>
        </span>
      );
    case "choice":
      return (
        <Select {...common} value={String(edit.input)} onChange={(event) => onChange({ input: event.target.value, factor: 1 })}>
          {(entry.choices ?? []).map((choice) => (
            <option key={choice} value={choice}>
              {choice}
            </option>
          ))}
        </Select>
      );
    case "bytes":
      return (
        <div className="flex gap-2">
          <Input
            {...common}
            inputMode="decimal"
            value={String(edit.input)}
            onChange={(event) => onChange({ input: event.target.value, factor: edit.factor })}
          />
          <Select
            aria-label={t("settings.unit")}
            className="w-24"
            value={edit.factor}
            onChange={(event) => onChange({ input: edit.input, factor: Number(event.target.value) })}
          >
            {BYTE_UNITS.map(({ label, factor }) => (
              <option key={label} value={factor}>
                {label}
              </option>
            ))}
          </Select>
        </div>
      );
    case "integer":
    case "number":
      return (
        <Input
          {...common}
          type="number"
          step={entry.kind === "integer" ? 1 : "any"}
          min={entry.minimum ?? undefined}
          max={entry.maximum ?? undefined}
          value={String(edit.input)}
          onChange={(event) => onChange({ input: event.target.value, factor: 1 })}
        />
      );
    default:
      return (
        <Input
          {...common}
          spellCheck={false}
          className="font-mono"
          value={String(edit.input)}
          onChange={(event) => onChange({ input: event.target.value, factor: 1 })}
        />
      );
  }
}

/**
 * The setting's label and help in the console's language; a setting the
 * console has no text for shows its variable and the server's description.
 */
export function settingText(
  t: (key: MessageKey) => string,
  entry: Pick<Entry, "name" | "description">,
): { label: string; help: string | null } {
  const key = `setting.${entry.name}`;
  if (!(key in en)) return { label: entry.name, help: entry.description };
  return { label: t(key as MessageKey), help: t(`${key}.help` as MessageKey) };
}

/**
 * The two reasons a setting is read-only here, told apart: where its value
 * comes from (the environment, an installation choice) and what the setting
 * is (critical, never changed from the console).
 */
const SOURCE_ICON: LucideIcon = Variable;
const FIXED_ICON: LucideIcon = Lock;

function IconBadge({ icon: Icon, label, hint }: { icon?: LucideIcon; label: string; hint: string }) {
  return (
    <span title={hint}>
      <Badge>
        {Icon ? <Icon aria-hidden className="mr-1 size-3" /> : null}
        {label}
      </Badge>
    </span>
  );
}

/** What the badges mean, said once rather than on every row. */
function Legend() {
  const { t } = useI18n();
  const items: [LucideIcon | undefined, string, string][] = [
    [SOURCE_ICON, t("settings.badge.environment"), t("settings.environmentHint")],
    [FIXED_ICON, t("settings.badge.fixed"), t("settings.fixedHint")],
    [undefined, t("settings.badge.restart"), t("settings.restartHint")],
  ];
  return (
    <ul className="grid gap-2 text-xs text-zinc-600 md:grid-cols-3 dark:text-zinc-400">
      {items.map(([Icon, label, hint]) => (
        <li key={label} className="space-y-1">
          <Badge>
            {Icon ? <Icon aria-hidden className="mr-1 size-3" /> : null}
            {label}
          </Badge>
          <p>{hint}</p>
        </li>
      ))}
    </ul>
  );
}

function SettingRow({
  entry,
  edit,
  error,
  onEdit,
  onDiscard,
}: {
  entry: Entry;
  edit: Edit | undefined;
  error: string | undefined;
  onEdit: (edit: Edit) => void;
  onDiscard: () => void;
}) {
  const { t, language } = useI18n();
  const id = useId();
  // What the operator typed, kept while it stands for the value shown: "1." on
  // the way to "1.5", or a unit picked while the amount is 0, is no edit yet,
  // and showing the saved spelling instead would undo the typing.
  const [typed, setTyped] = useState<TypedEdit | null>(null);
  const unset = { unset: t("settings.unset"), on: t("settings.on"), off: t("settings.off") };
  const text = settingText(t, entry);
  const current = edit ? (edit.reset ? editOf(entry, entry.default) : edit) : editOf(entry, entry.value);
  const shown = typed && toPayload(entry, typed) === toPayload(entry, current) ? typed : current;
  const describedBy = [`${id}-description`, error ? `${id}-error` : null].filter(Boolean).join(" ");

  return (
    <div className="grid gap-3 p-4 sm:grid-cols-[minmax(0,1fr)_minmax(12rem,18rem)]">
      <div className="min-w-0 space-y-1.5">
        <div className="flex flex-wrap items-center gap-2">
          {entry.editable ? (
            <label htmlFor={id} className="text-sm font-medium">
              {text.label}
            </label>
          ) : (
            <h3 className="text-sm font-medium">{text.label}</h3>
          )}
          {edit ? <Badge tone="info">{t("settings.badge.unsaved")}</Badge> : null}
          {!edit && entry.source === "console" ? <Badge tone="info">{t("settings.badge.changed")}</Badge> : null}
          {entry.source === "environment" ? (
            <IconBadge icon={SOURCE_ICON} label={t("settings.badge.environment")} hint={t("settings.environmentHint")} />
          ) : null}
          {entry.fixed ? (
            <IconBadge icon={FIXED_ICON} label={t("settings.badge.fixed")} hint={t("settings.fixedHint")} />
          ) : null}
          {entry.pending_restart ? (
            <Badge tone="warning">{t("settings.badge.pending")}</Badge>
          ) : entry.editable && entry.apply === "restart" ? (
            <span title={t("settings.restartHint")}>
              <Badge>{t("settings.badge.restart")}</Badge>
            </span>
          ) : null}
        </div>
        <code className="block break-all font-mono text-xs text-zinc-500">{entry.name}</code>
        <div id={`${id}-description`} className="space-y-1 text-xs text-zinc-500">
          {text.help ? <p className="max-w-prose text-zinc-600 dark:text-zinc-400">{text.help}</p> : null}
          <p>
            {t("settings.defaultValue", { value: shownValue(entry, entry.default, language, unset) })}
            {entry.pending_restart
              ? ` · ${t("settings.running", { value: shownValue(entry, entry.running_value, language, unset) })}`
              : ""}
          </p>
        </div>
      </div>
      <div className="space-y-1.5">
        {entry.editable ? (
          <>
            <Control
              entry={entry}
              edit={shown}
              id={id}
              describedBy={describedBy}
              invalid={Boolean(error)}
              onChange={(next) => {
                setTyped(next);
                onEdit(next);
              }}
            />
            {error ? (
              <p id={`${id}-error`} className="text-xs text-red-600 dark:text-red-400">
                {error}
              </p>
            ) : null}
            <div className="flex flex-wrap gap-1">
              {edit ? (
                <Button size="sm" variant="ghost" onClick={onDiscard}>
                  <Undo2 aria-hidden className="size-4" />
                  {t("settings.undo")}
                </Button>
              ) : entry.source === "console" ? (
                <Button size="sm" variant="ghost" onClick={() => onEdit({ reset: true })}>
                  <RotateCcw aria-hidden className="size-4" />
                  {t("settings.restoreDefault")}
                </Button>
              ) : null}
            </div>
          </>
        ) : (
          <code className="block break-all rounded-md bg-zinc-50 px-3 py-2 font-mono text-xs dark:bg-zinc-800/60">
            {shownValue(entry, entry.value, language, unset)}
          </code>
        )}
      </div>
    </div>
  );
}

function groupTitle(group: Group): MessageKey {
  return `settings.group.${group}` as MessageKey;
}

function groupHint(group: Group): MessageKey {
  return `settings.group.${group}.hint` as MessageKey;
}

function SettingsForm({ view, section }: { view: Schemas["ConfigView"]; section: Group }) {
  const { t } = useI18n();
  const toast = useToast();
  const update = useUpdateConfig();
  const navigate = useNavigate();
  const [draft, setDraft] = useDraft();
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [filter, setFilter] = useState("");
  const [onlyChanged, setOnlyChanged] = useState(false);

  const byName = useMemo(() => new Map(view.entries.map((entry) => [entry.name, entry])), [view.entries]);

  // A change saved elsewhere, or a setting locked meanwhile, drops its edit.
  useEffect(() => {
    setDraft((current) => {
      const kept = Object.fromEntries(
        Object.entries(current).filter(([name, edit]) => {
          const entry = byName.get(name);
          return entry?.editable && !isNoop(entry, edit);
        }),
      );
      return Object.keys(kept).length === Object.keys(current).length ? current : kept;
    });
  }, [byName, setDraft]);

  const needle = filter.trim().toLowerCase();
  const searching = needle !== "" || onlyChanged;
  const sections = useMemo(() => {
    const matches = (entry: Entry) => {
      if (onlyChanged && entry.source === "default" && !(entry.name in draft)) return false;
      if (needle === "") return true;
      const text = settingText(t, entry);
      return [entry.name, text.label, text.help ?? "", entry.description ?? ""].some((value) =>
        value.toLowerCase().includes(needle),
      );
    };
    if (!searching) return [{ group: section, entries: view.entries.filter((entry) => entry.group === section) }];
    return GROUPS.map((group) => ({
      group,
      entries: view.entries.filter((entry) => entry.group === group && matches(entry)),
    })).filter(({ entries }) => entries.length > 0);
  }, [view.entries, section, searching, needle, onlyChanged, draft, t]);

  const unsavedIn = (group: Group) =>
    Object.keys(draft).some((name) => byName.get(name)?.group === group);
  const matchCount = (group: Group) => sections.find((s) => s.group === group)?.entries.length ?? 0;

  const pending = view.entries
    .filter((entry) => entry.pending_restart)
    .map((entry) => settingText(t, entry).label);
  const invalidIn = (group: Group) =>
    Object.keys(errors).some((name) => byName.get(name)?.group === group);
  const count = Object.keys(draft).length;

  const edit = (entry: Entry, next: Edit) => {
    setErrors(({ [entry.name]: _, ...rest }) => rest);
    setDraft(({ [entry.name]: _, ...rest }) => (isNoop(entry, next) ? rest : { ...rest, [entry.name]: next }));
  };
  const discard = (name: string) => {
    setErrors(({ [name]: _, ...rest }) => rest);
    setDraft(({ [name]: _, ...rest }) => rest);
  };

  const save = () => {
    const values = Object.fromEntries(
      Object.entries(draft).map(([name, edit]) => [name, toPayload(byName.get(name)!, edit)]),
    );
    update.mutate(values, {
      onSuccess: (saved) => {
        // Only what now differs from the running value waits for a restart.
        const restart = saved.entries.some((entry) => entry.name in values && entry.pending_restart);
        // An edit made while the request was under way is still unsaved.
        setDraft((current) => Object.fromEntries(Object.entries(current).filter(([name, edit]) => edit !== draft[name])));
        setErrors({});
        toast.success(t(restart ? "settings.savedRestart" : "settings.saved"));
      },
      onError: (error) => {
        if (error instanceof ApiError && Object.keys(error.fields).length > 0) {
          setErrors(error.fields);
          toast.error(t("settings.saveFailed"));
          // Show a refused setting: the one being looked at may be fine.
          const groups = Object.keys(error.fields).flatMap((name) => byName.get(name)?.group ?? []);
          const shown = searching ? sections.map((s) => s.group) : [section];
          if (groups.length > 0 && !groups.some((group) => shown.includes(group))) {
            void navigate(`/settings/${groups[0]}`);
          }
        } else {
          toast.error(errorText(error, t));
        }
      },
    });
  };

  return (
    <div className="grid gap-6 lg:grid-cols-[13rem_minmax(0,1fr)]">
      <div className="space-y-3 lg:sticky lg:top-6 lg:self-start">
        <Input
          type="search"
          aria-label={t("settings.filter")}
          placeholder={t("settings.filter")}
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        />
        <Checkbox
          label={t("settings.onlyChanged")}
          checked={onlyChanged}
          onChange={(event) => setOnlyChanged(event.target.checked)}
        />
        <nav aria-label={t("settings.sections")}>
          <ul className="flex gap-1 overflow-x-auto lg:flex-col">
            {GROUPS.map((group) => (
              <li key={group} className="shrink-0">
                <Link
                  to={`/settings/${group}`}
                  onClick={() => {
                    setFilter("");
                    setOnlyChanged(false);
                  }}
                  aria-current={!searching && group === section ? "page" : undefined}
                  className={
                    "flex items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-sm transition-colors " +
                    (!searching && group === section
                      ? "bg-zinc-100 font-medium text-zinc-900 dark:bg-zinc-800 dark:text-zinc-50"
                      : "text-zinc-600 hover:bg-zinc-100 hover:text-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-100")
                  }
                >
                  <span>{t(groupTitle(group))}</span>
                  <span className="flex items-center gap-1.5">
                    {searching && matchCount(group) > 0 ? (
                      <span className="text-xs text-zinc-500">{matchCount(group)}</span>
                    ) : null}
                    {invalidIn(group) ? (
                      <span aria-hidden className="size-1.5 rounded-full bg-red-500" />
                    ) : unsavedIn(group) ? (
                      <span aria-hidden className="size-1.5 rounded-full bg-sky-500" />
                    ) : null}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </nav>
      </div>

      <div className="min-w-0 space-y-6">
        {pending.length > 0 ? (
          <div role="status" className="flex gap-3 rounded-lg bg-amber-50 p-4 text-sm text-amber-900 ring-1 ring-amber-200 dark:bg-amber-950 dark:text-amber-200 dark:ring-amber-900">
            <TriangleAlert aria-hidden className="mt-0.5 size-4 shrink-0" />
            <p>
              <RichText text={t("settings.restartBanner", { names: pending.join(", ") })} />
            </p>
          </div>
        ) : null}

        {sections.length === 0 ? <EmptyState message={t("settings.empty")} /> : null}

        {sections.map(({ group, entries }) => (
          <section key={group} aria-labelledby={`settings-${group}-title`} className="space-y-3">
            <div>
              <h2 id={`settings-${group}-title`} className={searching ? "text-sm font-semibold" : "text-lg font-semibold"}>
                {t(groupTitle(group))}
              </h2>
              <p className="text-sm text-zinc-500">{t(groupHint(group))}</p>
            </div>
            <Card className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {group === "tls" && !searching ? <TlsCard /> : null}
              {entries.map((entry) => (
                <SettingRow
                  key={entry.name}
                  entry={entry}
                  edit={draft[entry.name]}
                  error={errors[entry.name]}
                  onEdit={(next) => edit(entry, next)}
                  onDiscard={() => discard(entry.name)}
                />
              ))}
            </Card>
          </section>
        ))}

        <Legend />

        {count > 0 ? (
          <div className="sticky bottom-4 z-10 flex flex-wrap items-center justify-between gap-3 rounded-lg bg-white p-3 shadow-lg ring-1 ring-zinc-200 dark:bg-zinc-900 dark:ring-zinc-700">
            <p className="text-sm font-medium" aria-live="polite">
              {t("settings.unsavedCount", { count })}
            </p>
            <div className="flex gap-2">
              <Button
                variant="secondary"
                onClick={() => {
                  setDraft({});
                  setErrors({});
                }}
                disabled={update.isPending}
              >
                {t("settings.discard")}
              </Button>
              <Button variant="primary" onClick={save} loading={update.isPending}>
                {t("settings.save")}
              </Button>
            </div>
          </div>
        ) : null}
      </div>
    </div>
  );
}

export function isSettingsSection(value: string | undefined): value is Group {
  return GROUPS.includes(value as Group);
}

export function SettingsPage() {
  const { t } = useI18n();
  const config = useConfig();
  const { section } = useParams();
  if (!isSettingsSection(section)) return <Navigate to={`/settings/${GROUPS[0]}`} replace />;
  return (
    <>
      <PageHeader title={t("settings.title")} subtitle={t("settings.subtitle")} />
      {config.isPending ? (
        <LoadingState />
      ) : config.isError ? (
        <ErrorState error={config.error} onRetry={() => void config.refetch()} />
      ) : (
        <SettingsForm view={config.data} section={section} />
      )}
    </>
  );
}

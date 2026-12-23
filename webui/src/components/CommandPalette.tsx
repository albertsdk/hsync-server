// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { Database, LogOut, Search, Settings, User } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { ComponentType, KeyboardEvent as ReactKeyboardEvent } from "react";
import { useNavigate } from "react-router";

import { useAccounts, useBuckets } from "../api/queries";
import { useSession } from "../auth/session";
import { useI18n } from "../i18n";
import type { MessageKey } from "../i18n/en";
import { NAV, SETTINGS_SECTIONS } from "./nav";

const MAX_RESULTS = 50;

export interface Command {
  id: string;
  group: MessageKey;
  label: string;
  hint?: string;
  icon: ComponentType<{ className?: string }>;
  run: () => void;
}

/** Ctrl+K, or Cmd+K on a Mac. */
export function isPaletteShortcut(event: KeyboardEvent): boolean {
  return (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "k";
}

const fold = (text: string) =>
  text
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "")
    .toLowerCase();

/**
 * Commands whose label contains *query*, case and accents ignored. Groups keep
 * their order; inside each, labels that start with the query come first.
 */
export function rankCommands(commands: Command[], query: string): Command[] {
  const needle = fold(query.trim());
  if (!needle) return commands.slice(0, MAX_RESULTS);
  const groups = new Map<MessageKey, { starts: Command[]; contains: Command[] }>();
  for (const command of commands) {
    const label = fold(command.label);
    const at = label.indexOf(needle);
    if (at < 0) continue;
    let group = groups.get(command.group);
    if (!group) groups.set(command.group, (group = { starts: [], contains: [] }));
    (at === 0 ? group.starts : group.contains).push(command);
  }
  return [...groups.values()].flatMap(({ starts, contains }) => [...starts, ...contains]).slice(0, MAX_RESULTS);
}

function useCommands(close: () => void): Command[] {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { logout } = useSession();
  const accounts = useAccounts();
  const buckets = useBuckets();
  const go = (to: string) => () => {
    close();
    void navigate(to);
  };
  return [
    ...NAV.map(({ to, label, icon }) => ({
      id: `page:${to}`,
      group: "palette.pages" as const,
      label: t(label),
      icon,
      run: go(to),
    })),
    ...SETTINGS_SECTIONS.map((section) => ({
      id: `settings:${section}`,
      group: "palette.pages" as const,
      label: `${t("nav.settings")} › ${t(`settings.group.${section}`)}`,
      icon: Settings,
      run: go(`/settings/${section}`),
    })),
    ...(accounts.data ?? []).map((account) => ({
      id: `account:${account.id}`,
      group: "palette.accounts" as const,
      label: account.name,
      hint: t(account.role === "admin" ? "accounts.role.admin" : "accounts.role.client"),
      icon: User,
      run: go(`/accounts?q=${encodeURIComponent(account.name)}`),
    })),
    ...(buckets.data ?? []).map((bucket) => ({
      id: `bucket:${bucket.name}`,
      group: "palette.buckets" as const,
      label: bucket.name,
      hint: bucket.owner?.name,
      icon: Database,
      run: go(`/buckets/${encodeURIComponent(bucket.name)}`),
    })),
    {
      id: "action:logout",
      group: "palette.actions" as const,
      label: t("nav.logout"),
      icon: LogOut,
      run: () => {
        close();
        void logout();
      },
    },
  ];
}

/**
 * Jump to any page, account or bucket by typing. A combobox over a listbox
 * (WAI-ARIA): focus stays in the field, arrows move the active option.
 */
function Palette({ onClose }: { onClose: () => void }) {
  const { t } = useI18n();
  const dialog = useRef<HTMLDialogElement>(null);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const listId = useId();
  const commands = useCommands(onClose);
  const results = rankCommands(commands, query);
  const optionId = (index: number) => `${listId}-${index}`;

  useEffect(() => {
    const element = dialog.current;
    if (element && !element.open) element.showModal?.();
  }, []);
  useEffect(() => {
    document.getElementById(optionId(active))?.scrollIntoView?.({ block: "nearest" });
  });

  const onKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "ArrowDown") setActive((i) => Math.min(results.length - 1, i + 1));
    else if (event.key === "ArrowUp") setActive((i) => Math.max(0, i - 1));
    else if (event.key === "Home") setActive(0);
    else if (event.key === "End") setActive(Math.max(0, results.length - 1));
    else if (event.key === "Enter") results[active]?.run();
    else return;
    event.preventDefault();
  };

  return (
    <dialog
      ref={dialog}
      aria-label={t("palette.title")}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onClick={(event) => {
        // A click on the backdrop lands on the dialog element itself.
        if (event.target === dialog.current) onClose();
      }}
      className="mx-auto mt-[12vh] w-full max-w-xl rounded-xl bg-white p-0 text-zinc-900 shadow-2xl backdrop:bg-zinc-950/40 dark:bg-zinc-900 dark:text-zinc-100"
    >
      <div className="flex items-center gap-2 border-b border-zinc-200 px-4 dark:border-zinc-800">
        <Search aria-hidden className="size-4 text-zinc-400" />
        <input
          role="combobox"
          aria-expanded="true"
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={results.length ? optionId(active) : undefined}
          aria-label={t("palette.title")}
          placeholder={t("palette.placeholder")}
          autoFocus
          autoComplete="off"
          spellCheck={false}
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setActive(0);
          }}
          onKeyDown={onKeyDown}
          className="h-12 w-full bg-transparent text-sm outline-none placeholder:text-zinc-400"
        />
      </div>
      <ul id={listId} role="listbox" aria-label={t("palette.title")} className="max-h-80 overflow-y-auto p-2">
        {results.length === 0 ? (
          <li role="presentation" className="px-3 py-6 text-center text-sm text-zinc-500">
            {t("palette.empty")}
          </li>
        ) : (
          results.map((command, index) => {
            const Icon = command.icon;
            const header = index === 0 || results[index - 1]!.group !== command.group;
            return (
              <li key={command.id} role="presentation">
                {header ? (
                  <p role="presentation" className="px-3 pb-1 pt-2 text-xs font-medium text-zinc-500">
                    {t(command.group)}
                  </p>
                ) : null}
                <div
                  id={optionId(index)}
                  role="option"
                  aria-selected={index === active}
                  onMouseMove={() => setActive(index)}
                  onClick={() => command.run()}
                  className={
                    "flex cursor-pointer items-center gap-3 rounded-md px-3 py-2 text-sm " +
                    (index === active ? "bg-zinc-100 dark:bg-zinc-800" : "")
                  }
                >
                  <Icon aria-hidden className="size-4 shrink-0 text-zinc-500" />
                  <span className="min-w-0 flex-1 truncate">{command.label}</span>
                  {command.hint ? <span className="text-xs text-zinc-500">{command.hint}</span> : null}
                </div>
              </li>
            );
          })
        )}
      </ul>
    </dialog>
  );
}

export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  // Mounted only while open: every opening starts from an empty query, and the
  // account and bucket lists load only when the palette is used.
  return open ? <Palette onClose={onClose} /> : null;
}

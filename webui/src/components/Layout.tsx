// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { LogOut, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, Outlet } from "react-router";

import { useSession, useSignedIn } from "../auth/session";
import { LANGUAGE_NAMES, LANGUAGES, useI18n, type Language } from "../i18n";
import { useUnsavedSettingsGuard } from "../lib/settingsDraft";
import { THEME_CHOICES, useTheme, type ThemeChoice } from "../lib/theme";
import { CommandPalette, isPaletteShortcut } from "./CommandPalette";
import { Logo } from "./common";
import { NAV } from "./nav";
import { Button } from "./ui/button";

const SHORTCUT_LABEL = /Mac|iPhone|iPad/.test(globalThis.navigator?.userAgent ?? "") ? "⌘K" : "Ctrl K";

// The two pickers share a row where it is wide enough; in the sidebar a long
// language name ("Português (Brasil)") wraps them onto a row each.
const SELECT =
  "min-w-32 flex-1 rounded-md border-0 bg-transparent py-1 pl-2 pr-7 text-xs ring-1 ring-inset ring-zinc-300 dark:ring-zinc-700";

// Rendered twice (sidebar and narrow-screen bar): one theme state, owned by
// Layout, and no element ids, which would repeat.
function Preferences({ theme, setTheme }: { theme: ThemeChoice; setTheme: (choice: ThemeChoice) => void }) {
  const { t, language, setLanguage } = useI18n();
  return (
    <div className="flex flex-wrap items-center gap-2">
      <select
        aria-label={t("theme.label")}
        className={SELECT}
        value={theme}
        onChange={(event) => setTheme(event.target.value as ThemeChoice)}
      >
        {THEME_CHOICES.map((choice) => (
          <option key={choice} value={choice}>
            {t(`theme.${choice}`)}
          </option>
        ))}
      </select>
      <select
        aria-label={t("language.label")}
        className={SELECT}
        value={language}
        onChange={(event) => setLanguage(event.target.value as Language)}
      >
        {LANGUAGES.map((code) => (
          <option key={code} value={code}>
            {LANGUAGE_NAMES[code]}
          </option>
        ))}
      </select>
    </div>
  );
}

export function Layout() {
  const { t } = useI18n();
  const [theme, setTheme] = useTheme();
  const { logout } = useSession();
  const session = useSignedIn();
  const [paletteOpen, setPaletteOpen] = useState(false);
  useUnsavedSettingsGuard();

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!isPaletteShortcut(event)) return;
      event.preventDefault();
      setPaletteOpen((open) => !open);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const navItem = ({ isActive }: { isActive: boolean }) =>
    "flex items-center gap-2.5 rounded-md px-3 py-2 text-sm font-medium transition-colors " +
    (isActive
      ? "bg-zinc-100 text-zinc-900 dark:bg-zinc-800 dark:text-zinc-50"
      : "text-zinc-600 hover:bg-zinc-100 hover:text-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-100");

  return (
    <div className="min-h-dvh md:flex">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded-md focus:bg-white focus:px-3 focus:py-2 focus:shadow"
      >
        {t("app.skipToContent")}
      </a>
      {/* Pinned to the viewport on wide screens: the account, preferences and
          logout stay in view however long the page is. */}
      <aside className="border-b border-zinc-200 bg-white md:sticky md:top-0 md:flex md:h-dvh md:w-60 md:shrink-0 md:flex-col md:border-b-0 md:border-r dark:border-zinc-800 dark:bg-zinc-900">
        <div className="flex h-14 items-center px-4">
          <Logo className="h-9" />
          <span className="ml-2 rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400">
            Admin
          </span>
        </div>
        <div className="px-2 pb-2">
          <button
            type="button"
            onClick={() => setPaletteOpen(true)}
            aria-keyshortcuts="Control+K Meta+K"
            className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-500 ring-1 ring-inset ring-zinc-200 hover:bg-zinc-50 dark:ring-zinc-800 dark:hover:bg-zinc-800"
          >
            <Search aria-hidden className="size-4" />
            <span className="flex-1 text-left">{t("palette.open")}</span>
            <kbd className="font-sans text-xs text-zinc-400">{SHORTCUT_LABEL}</kbd>
          </button>
        </div>
        <nav aria-label={t("nav.main")} className="flex gap-1 overflow-x-auto px-2 pb-2 md:min-h-0 md:flex-1 md:flex-col md:overflow-y-auto md:pb-0">
          {NAV.map(({ to, label, icon: Icon }) => (
            <NavLink key={to} to={to} end={to === "/"} className={navItem}>
              <Icon aria-hidden className="size-4" />
              {t(label)}
            </NavLink>
          ))}
        </nav>
        <div className="hidden space-y-3 border-t border-zinc-200 p-4 md:block dark:border-zinc-800">
          <p className="truncate text-xs text-zinc-500">
            {t("nav.signedInAs", { name: session.account_name })}
          </p>
          <Preferences theme={theme} setTheme={setTheme} />
          <Button variant="ghost" size="sm" className="w-full justify-start" onClick={() => void logout()}>
            <LogOut aria-hidden className="size-4" />
            {t("nav.logout")}
          </Button>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex items-center justify-between gap-2 border-b border-zinc-200 px-4 py-2 md:hidden dark:border-zinc-800">
          <Preferences theme={theme} setTheme={setTheme} />
          <Button variant="ghost" size="sm" onClick={() => void logout()}>
            <LogOut aria-hidden className="size-4" />
            {t("nav.logout")}
          </Button>
        </div>
        <main id="main" tabIndex={-1} className="mx-auto w-full max-w-6xl flex-1 px-4 py-8 sm:px-6 lg:px-8">
          <Outlet />
        </main>
      </div>
      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} />
    </div>
  );
}

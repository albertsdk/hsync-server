// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { Database, LayoutDashboard, LogOut, Plug, ScrollText, Settings, Users, Wrench } from "lucide-react";
import type { ComponentType } from "react";
import { NavLink, Outlet } from "react-router";

import { useSession, useSignedIn } from "../auth/session";
import { LANGUAGE_NAMES, LANGUAGES, useI18n, type Language } from "../i18n";
import type { MessageKey } from "../i18n/en";
import { THEME_CHOICES, useTheme, type ThemeChoice } from "../lib/theme";
import { Logo } from "./common";
import { Button } from "./ui/button";

const NAV: { to: string; label: MessageKey; icon: ComponentType<{ className?: string }> }[] = [
  { to: "/", label: "nav.dashboard", icon: LayoutDashboard },
  { to: "/accounts", label: "nav.accounts", icon: Users },
  { to: "/buckets", label: "nav.buckets", icon: Database },
  { to: "/connections", label: "nav.connections", icon: Plug },
  { to: "/maintenance", label: "nav.maintenance", icon: Wrench },
  { to: "/audit", label: "nav.audit", icon: ScrollText },
  { to: "/settings", label: "nav.settings", icon: Settings },
];

const SELECT =
  "rounded-md border-0 bg-transparent py-1 pl-2 pr-7 text-xs ring-1 ring-inset ring-zinc-300 dark:ring-zinc-700";

// Rendered twice (sidebar and narrow-screen bar): one theme state, owned by
// Layout, and no element ids, which would repeat.
function Preferences({ theme, setTheme }: { theme: ThemeChoice; setTheme: (choice: ThemeChoice) => void }) {
  const { t, language, setLanguage } = useI18n();
  return (
    <div className="flex items-center gap-2">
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
      <aside className="border-b border-zinc-200 bg-white md:flex md:w-60 md:shrink-0 md:flex-col md:border-b-0 md:border-r dark:border-zinc-800 dark:bg-zinc-900">
        <div className="flex h-14 items-center px-4">
          <Logo className="h-5" />
          <span className="ml-2 rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400">
            Admin
          </span>
        </div>
        <nav aria-label={t("nav.main")} className="flex gap-1 overflow-x-auto px-2 pb-2 md:flex-1 md:flex-col md:pb-0">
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
    </div>
  );
}

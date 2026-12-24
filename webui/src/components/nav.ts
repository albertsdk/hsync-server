// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { Database, LayoutDashboard, Plug, ScrollText, Settings, Users, Wrench } from "lucide-react";
import type { ComponentType } from "react";

import type { MessageKey } from "../i18n/en";

/** The console's pages: the sidebar and the command palette list them. */
export const NAV: { to: string; label: MessageKey; icon: ComponentType<{ className?: string }> }[] = [
  { to: "/", label: "nav.dashboard", icon: LayoutDashboard },
  { to: "/accounts", label: "nav.accounts", icon: Users },
  { to: "/buckets", label: "nav.buckets", icon: Database },
  { to: "/connections", label: "nav.connections", icon: Plug },
  { to: "/maintenance", label: "nav.maintenance", icon: Wrench },
  { to: "/audit", label: "nav.audit", icon: ScrollText },
  { to: "/settings", label: "nav.settings", icon: Settings },
];

/** The settings sections, in the server's order (``hsync_server/settings_overrides.py::GROUPS``). */
export const SETTINGS_SECTIONS = [
  "network",
  "security",
  "tls",
  "storage",
  "transfers",
  "rate_limits",
  "websocket",
  "logging",
  "development",
] as const;

export type SettingsSection = (typeof SETTINGS_SECTIONS)[number];

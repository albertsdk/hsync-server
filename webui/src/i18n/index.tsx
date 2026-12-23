// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

import { de } from "./de";
import { en, type Message, type MessageKey } from "./en";
import { es } from "./es";
import { fr } from "./fr";
import { it } from "./it";
import { ja } from "./ja";
import { nl } from "./nl";
import { pl } from "./pl";
import { pt } from "./pt";
import { ru } from "./ru";
import { zh } from "./zh";

// The languages of the whole HSYNC platform (desktop, Android, WD package).
const DICTIONARIES = { de, en, es, fr, it, nl, pl, pt, ru, zh, ja } as const;
export type Language = keyof typeof DICTIONARIES;

/** In the order the picker shows them: alphabetical by their own name. */
export const LANGUAGES: readonly Language[] = ["de", "en", "es", "fr", "it", "nl", "pl", "pt", "ru", "zh", "ja"];

/** Each language in its own name, never translated. */
export const LANGUAGE_NAMES: Record<Language, string> = {
  de: "Deutsch",
  en: "English",
  es: "Español",
  fr: "Français",
  it: "Italiano",
  nl: "Nederlands",
  pl: "Polski",
  pt: "Português (Brasil)",
  ru: "Русский",
  zh: "中文（简体）",
  ja: "日本語",
};

/**
 * The BCP 47 tag of each language, for the page's lang attribute and for Intl:
 * the script matters to CJK fonts, which draw shared characters differently.
 */
export const LANGUAGE_TAGS: Record<Language, string> = {
  de: "de",
  en: "en",
  es: "es",
  fr: "fr",
  it: "it",
  nl: "nl",
  pl: "pl",
  pt: "pt-BR",
  ru: "ru",
  zh: "zh-Hans",
  ja: "ja",
};

/**
 * The CLDR plural categories each language distinguishes for whole numbers:
 * a counted message gives exactly these forms (as the desktop app does).
 */
export const PLURAL_CATEGORIES: Record<Language, readonly Intl.LDMLPluralRule[]> = {
  de: ["one", "other"],
  en: ["one", "other"],
  es: ["one", "other"],
  fr: ["one", "other"],
  it: ["one", "other"],
  nl: ["one", "other"],
  pl: ["one", "few", "many"],
  pt: ["one", "other"],
  ru: ["one", "few", "many"],
  zh: ["other"],
  ja: ["other"],
};

const STORAGE_KEY = "hsync-admin-language";

type Params = Record<string, string | number>;

interface I18n {
  language: Language;
  setLanguage: (language: Language) => void;
  t: (key: MessageKey, params?: Params) => string;
}

export function detectLanguage(): Language {
  const stored = localStorage.getItem(STORAGE_KEY);
  if (stored && stored in DICTIONARIES) return stored as Language;
  const preferred = navigator.languages.map((tag) => tag.slice(0, 2).toLowerCase());
  return (preferred.find((tag) => tag in DICTIONARIES) as Language | undefined) ?? "en";
}

/** The message *key* in *language*, its {placeholders} filled from *params*. */
export function translate(language: Language, key: MessageKey, params?: Params): string {
  const template = pick(language, DICTIONARIES[language][key], params?.count);
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) =>
    name in params ? String(params[name]) : match,
  );
}

/** A counted message's form for *count*, by the language's plural rules. */
function pick(language: Language, message: Message, count: Params[string] | undefined): string {
  if (typeof message === "string") return message;
  // Intl may name a category the language uses only for other numbers (the
  // French "many" of a million): "other", then any form, stands in for it.
  const category = new Intl.PluralRules(LANGUAGE_TAGS[language]).select(typeof count === "number" ? count : 0);
  return message[category] ?? message.other ?? Object.values(message)[0] ?? "";
}

const I18nContext = createContext<I18n | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [language, setLanguageState] = useState<Language>(detectLanguage);

  useEffect(() => {
    document.documentElement.lang = LANGUAGE_TAGS[language];
  }, [language]);

  const setLanguage = useCallback((next: Language) => {
    localStorage.setItem(STORAGE_KEY, next);
    setLanguageState(next);
  }, []);

  const value = useMemo<I18n>(
    () => ({
      language,
      setLanguage,
      t: (key, params) => translate(language, key, params),
    }),
    [language, setLanguage],
  );
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18n {
  const context = useContext(I18nContext);
  if (!context) throw new Error("useI18n outside I18nProvider");
  return context;
}

// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

import { en, type MessageKey } from "./en";
import { it } from "./it";

const DICTIONARIES = { en, it } as const;
export type Language = keyof typeof DICTIONARIES;
export const LANGUAGES: readonly Language[] = ["en", "it"];
export const LANGUAGE_NAMES: Record<Language, string> = { en: "English", it: "Italiano" };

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

/**
 * The message *key* in *language*, its {placeholders} filled from *params*.
 *
 * A message with a count is written "singular|plural": the form follows
 * Intl.PluralRules for params.count ("one" picks the first). English and
 * Italian need no other forms.
 */
export function translate(language: Language, key: MessageKey, params?: Params): string {
  let template: string = DICTIONARIES[language][key];
  if (template.includes("|") && typeof params?.count === "number") {
    const [one, other] = template.split("|");
    template = new Intl.PluralRules(language).select(params.count) === "one" ? one! : other!;
  }
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (match, name: string) =>
    name in params ? String(params[name]) : match,
  );
}

const I18nContext = createContext<I18n | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [language, setLanguageState] = useState<Language>(detectLanguage);

  useEffect(() => {
    document.documentElement.lang = language;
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

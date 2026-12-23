// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { describe, expect, it as test } from "vitest";

import { de } from "./de";
import { en, type Message, type MessageKey } from "./en";
import { es } from "./es";
import { fr } from "./fr";
import { LANGUAGE_NAMES, LANGUAGES, PLURAL_CATEGORIES, translate, type Language } from "./index";
import { it } from "./it";
import { ja } from "./ja";
import { nl } from "./nl";
import { pl } from "./pl";
import { pt } from "./pt";
import { ru } from "./ru";
import { zh } from "./zh";

const DICTIONARIES: Record<Language, Record<MessageKey, Message>> = { de, en, es, fr, it, nl, pl, pt, ru, zh, ja };
const KEYS = Object.keys(en) as MessageKey[];
const forms = (message: Message) => (typeof message === "string" ? [message] : Object.values(message));
// Each plural form may leave out or repeat a placeholder: compare the set.
const placeholders = (message: Message) =>
  [...new Set(forms(message).flatMap((text) => [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1])))].sort();

describe("languages", () => {
  test("every language is offered, each in its own name", () => {
    expect([...LANGUAGES].sort()).toEqual(Object.keys(DICTIONARIES).sort());
    expect(Object.keys(LANGUAGE_NAMES).sort()).toEqual([...LANGUAGES].sort());
  });

  test("CLDR agrees with the plural categories of every language", () => {
    for (const language of LANGUAGES) {
      const rules = new Intl.PluralRules(language);
      const seen = new Set(Array.from({ length: 200 }, (_, n) => rules.select(n)));
      expect([...seen].sort()).toEqual([...PLURAL_CATEGORIES[language]].sort());
    }
  });
});

describe.each(LANGUAGES)("%s", (language) => {
  const dictionary = DICTIONARIES[language];

  test("has exactly the English keys", () => {
    expect(Object.keys(dictionary).sort()).toEqual([...KEYS].sort());
  });

  test("keeps every placeholder", () => {
    for (const key of KEYS) expect([key, placeholders(dictionary[key])]).toEqual([key, placeholders(en[key])]);
  });

  test("counts with exactly its plural categories, where English counts", () => {
    for (const key of KEYS) {
      const message = dictionary[key];
      if (typeof en[key] === "string") {
        expect([key, typeof message]).toEqual([key, "string"]);
        continue;
      }
      expect([key, typeof message === "string" ? [] : Object.keys(message).sort()]).toEqual([
        key,
        [...PLURAL_CATEGORIES[language]].sort(),
      ]);
    }
  });

  test("leaves no message empty", () => {
    for (const key of KEYS) for (const text of forms(dictionary[key])) expect([key, text.trim()]).not.toEqual([key, ""]);
  });

  test("renders every counted message with {count} filled", () => {
    for (const key of KEYS) {
      if (typeof en[key] === "string") continue;
      for (const count of [0, 1, 2, 5, 21, 22, 25, 101]) {
        expect(translate(language, key, { count, freed: "1 MB", used: "2 MB", size: "3 MB" })).not.toMatch(/\{\w+\}/);
      }
    }
  });
});

describe("translate", () => {
  test("fills placeholders", () => {
    expect(translate("en", "nav.signedInAs", { name: "ops" })).toBe("Signed in as ops");
  });

  test("leaves unknown placeholders visible", () => {
    expect(translate("en", "nav.signedInAs")).toBe("Signed in as {name}");
  });

  test("picks the plural form by count", () => {
    expect(translate("en", "maintenance.deleted", { count: 1 })).toBe("1 file deleted.");
    expect(translate("en", "maintenance.deleted", { count: 0 })).toBe("0 files deleted.");
    expect(translate("it", "maintenance.deleted", { count: 1 })).toBe("1 file eliminato.");
    expect(translate("it", "history.more", { count: 1 })).toBe("Un'altra: restringi il filtro per vederla.");
    expect(translate("ru", "maintenance.deleted", { count: 3 })).toBe("Удалено 3 файла.");
    expect(translate("ru", "maintenance.deleted", { count: 5 })).toBe("Удалено 5 файлов.");
    expect(translate("ru", "maintenance.deleted", { count: 21 })).toBe("Удалён 21 файл.");
    expect(translate("pl", "maintenance.deleteCount", { count: 22 })).toBe("Usuń 22 pliki");
    expect(translate("ja", "maintenance.deleted", { count: 1 })).toBe("1 件のファイルを削除しました。");
  });
});

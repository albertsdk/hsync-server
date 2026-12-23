// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { describe, expect, it as test } from "vitest";

import { en, type MessageKey } from "./en";
import { translate } from "./index";
import { it } from "./it";

// Each plural form may repeat a placeholder: compare the set.
const placeholders = (text: string) => [...new Set([...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]))].sort();

describe("dictionaries", () => {
  test("Italian has exactly the English keys", () => {
    expect(Object.keys(it).sort()).toEqual(Object.keys(en).sort());
  });

  test.each(Object.keys(en) as MessageKey[])("%s keeps its placeholders", (key) => {
    expect(placeholders(it[key])).toEqual(placeholders(en[key]));
  });

  test("a plural message has a singular and a plural form, each non-empty", () => {
    for (const text of [...Object.values(en), ...Object.values(it)]) {
      if (!text.includes("|")) continue;
      const forms = text.split("|");
      expect(forms).toHaveLength(2);
      for (const form of forms) expect(form.trim()).not.toBe("");
    }
  });

  test("no message is left empty", () => {
    for (const text of [...Object.values(en), ...Object.values(it)]) expect(text.trim()).not.toBe("");
  });
});

describe("translate", () => {
  test("fills placeholders", () => {
    expect(translate("en", "nav.signedInAs", { name: "ops" })).toBe("Signed in as ops");
  });

  test("picks the plural form by count", () => {
    expect(translate("en", "maintenance.deleted", { count: 1 })).toBe("1 file deleted.");
    expect(translate("en", "maintenance.deleted", { count: 0 })).toBe("0 files deleted.");
    expect(translate("it", "maintenance.deleted", { count: 1 })).toBe("1 file eliminato.");
    expect(translate("it", "maintenance.deleted", { count: 3 })).toBe("3 file eliminati.");
    expect(translate("it", "history.more", { count: 1 })).toBe("Un'altra: restringi il filtro per vederla.");
  });

  test("leaves unknown placeholders visible", () => {
    expect(translate("en", "nav.signedInAs")).toBe("Signed in as {name}");
  });
});

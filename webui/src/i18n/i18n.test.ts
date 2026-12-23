// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { describe, expect, it as test } from "vitest";

import { en, type MessageKey } from "./en";
import { translate } from "./index";
import { it } from "./it";

const placeholders = (text: string) => [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();

describe("dictionaries", () => {
  test("Italian has exactly the English keys", () => {
    expect(Object.keys(it).sort()).toEqual(Object.keys(en).sort());
  });

  test.each(Object.keys(en) as MessageKey[])("%s keeps its placeholders", (key) => {
    expect(placeholders(it[key])).toEqual(placeholders(en[key]));
  });

  test("no message is left empty", () => {
    for (const text of [...Object.values(en), ...Object.values(it)]) expect(text.trim()).not.toBe("");
  });
});

describe("translate", () => {
  test("fills placeholders", () => {
    expect(translate("en", "nav.signedInAs", { name: "ops" })).toBe("Signed in as ops");
  });

  test("leaves unknown placeholders visible", () => {
    expect(translate("en", "nav.signedInAs")).toBe("Signed in as {name}");
  });
});

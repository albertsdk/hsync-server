// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { describe, expect, it } from "vitest";

import { toApiError } from "../api/client";
import { translate } from "../i18n";
import type { MessageKey } from "../i18n/en";
import { errorText } from "./errors";

const it_ = (key: MessageKey, params?: Record<string, string | number>) => translate("it", key, params);

describe("errorText", () => {
  it("translates a refusal by its reason, with the count it names", () => {
    const error = toApiError(409, {
      error: "HSYNC-3004",
      message: "Account owns 2 bucket(s).",
      details: { reason: "owns_buckets", owned: 2 },
    });
    expect(errorText(error, it_)).toBe(
      "L'account possiede 2 bucket: trasferiscili, oppure elimina anche i bucket che possiede.",
    );
  });

  it("translates a refusal by its code when it has no reason", () => {
    expect(errorText(toApiError(404, { error: "HSYNC-2001", message: "Bucket not found" }), it_)).toBe(
      "Il bucket non esiste più.",
    );
  });

  it("falls back to the status, then to the server's own message", () => {
    expect(errorText(toApiError(429, { error: "Rate limit exceeded" }), it_)).toBe(
      "Troppe richieste da questo indirizzo: attendi un minuto e riprova.",
    );
    expect(errorText(toApiError(400, { error: "HSYNC-1000", message: "Bad value" }), it_)).toBe("Bad value");
    expect(errorText(new TypeError("Failed to fetch"), it_)).toBe("Il server non è raggiungibile.");
  });
});

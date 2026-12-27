// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { describe, expect, it } from "vitest";

import { expiryBody, expiryError, expiryOf, type Expiry } from "./ExpiryField";

const NOW = new Date(2030, 0, 15, 10).getTime();

function expiry(fields: Partial<Expiry>): Expiry {
  return { mode: "never", days: "", date: "", current: null, ...fields };
}

describe("key expiry", () => {
  it("starts from never for a key without an expiry", () => {
    expect(expiryOf(null, NOW)).toEqual(expiry({ mode: "never" }));
  });

  it("keeps a coming expiry to the second, even later today", () => {
    const later = new Date(2030, 0, 15, 13, 20).getTime() / 1000;
    expect(expiryOf(later, NOW)).toEqual(expiry({ mode: "keep", current: later }));
    expect(expiryError(expiryOf(later, NOW), NOW)).toBeNull();
    expect(new Date(expiryBody(expiryOf(later, NOW)).expires_at!).getTime()).toBe(later * 1000);
  });

  it("asks for a choice when the expiry has passed, rather than lifting it", () => {
    const passed = expiryOf(NOW / 1000 - 60, NOW);
    expect(passed.mode).toBe("date");
    expect(expiryError(passed, NOW)).toBe("accounts.expiry.invalidDate");
  });

  it("refuses a kept expiry that has passed meanwhile", () => {
    expect(expiryError(expiry({ mode: "keep", current: NOW / 1000 - 1 }), NOW)).toBe("accounts.expiry.invalidDate");
  });

  it("refuses a day that is not after today and a count that is not a whole number of days", () => {
    expect(expiryError(expiry({ mode: "date", date: "2030-01-15" }), NOW)).toBe("accounts.expiry.invalidDate");
    expect(expiryError(expiry({ mode: "date", date: "2030-01-16" }), NOW)).toBeNull();
    expect(expiryError(expiry({ mode: "days", days: "1.5" }), NOW)).toBe("accounts.expiry.invalidDays");
    expect(expiryError(expiry({ mode: "days", days: "0" }), NOW)).toBe("accounts.expiry.invalidDays");
    expect(expiryError(expiry({ mode: "days", days: "36500" }), NOW)).toBeNull();
    expect(expiryError(expiry({ mode: "days", days: "36501" }), NOW)).toBe("accounts.expiry.invalidDays");
    expect(expiryError(expiry({ mode: "never" }), NOW)).toBeNull();
  });

  it("sends the end of the chosen local day, or the number of days", () => {
    const body = expiryBody(expiry({ mode: "date", date: "2030-03-01" }));
    expect(new Date(body.expires_at!).getTime()).toBe(new Date(2030, 2, 1, 23, 59, 59).getTime());
    expect(expiryBody(expiry({ mode: "days", days: "30" }))).toEqual({ expires_at: null, valid_days: 30 });
    expect(expiryBody(expiry({ mode: "never" }))).toEqual({ expires_at: null, valid_days: null });
  });
});

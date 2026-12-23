// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { describe, expect, it } from "vitest";

import { expiryBody, expiryError, expiryOf } from "./ExpiryField";

const NOW = new Date(2030, 0, 15, 10).getTime();

describe("key expiry", () => {
  it("starts from the current expiry day, or never when it has none or has passed", () => {
    expect(expiryOf(null, NOW).mode).toBe("never");
    expect(expiryOf(NOW / 1000 - 60, NOW).mode).toBe("never");
    expect(expiryOf(new Date(2030, 2, 1, 8).getTime() / 1000, NOW)).toEqual({ mode: "date", days: "", date: "2030-03-01" });
  });

  it("refuses a day that is not after today and a count that is not a whole number of days", () => {
    expect(expiryError({ mode: "date", days: "", date: "2030-01-15" }, NOW)).toBe("accounts.expiry.invalidDate");
    expect(expiryError({ mode: "date", days: "", date: "2030-01-16" }, NOW)).toBeNull();
    expect(expiryError({ mode: "days", days: "1.5", date: "" }, NOW)).toBe("accounts.expiry.invalidDays");
    expect(expiryError({ mode: "days", days: "0", date: "" }, NOW)).toBe("accounts.expiry.invalidDays");
    expect(expiryError({ mode: "never", days: "", date: "" }, NOW)).toBeNull();
  });

  it("sends the end of the chosen local day, or the number of days", () => {
    const body = expiryBody({ mode: "date", days: "", date: "2030-03-01" });
    expect(new Date(body.expires_at!).getTime()).toBe(new Date(2030, 2, 1, 23, 59, 59).getTime());
    expect(expiryBody({ mode: "days", days: "30", date: "" })).toEqual({ expires_at: null, valid_days: 30 });
    expect(expiryBody({ mode: "never", days: "", date: "" })).toEqual({ expires_at: null, valid_days: null });
  });
});

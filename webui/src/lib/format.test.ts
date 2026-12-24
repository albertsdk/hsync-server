// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { describe, expect, it } from "vitest";

import { formatBytes, formatDuration, formatRelative } from "./format";

describe("formatBytes", () => {
  it.each([
    [0, "0 byte"],
    [1023, "1,023 byte"],
    [1024, "1 kB"],
    [1536, "1.5 kB"],
    [150 * 1024 ** 2, "150 MB"],
    [3 * 1024 ** 5, "3 PB"],
  ])("%d bytes reads %s", (bytes, expected) => {
    expect(formatBytes(bytes, "en")).toBe(expected);
  });

  it("follows the locale, unit symbols included", () => {
    expect(formatBytes(1536, "it")).toBe("1,5 kB");
    // French separates with a narrow no-break space.
    expect(formatBytes(1.5 * 1024 ** 3, "fr").replace(/\s/g, " ")).toBe("1,5 Go");
    expect(formatBytes(1.5 * 1024 ** 3, "ru")).toBe("1,5 ГБ");
  });
});

describe("formatRelative", () => {
  const now = 1_700_000_000_000;

  it("picks the largest fitting unit", () => {
    expect(formatRelative(now / 1000 - 90, "en", now)).toBe("2 minutes ago");
    expect(formatRelative(now / 1000 + 3 * 86_400, "en", now)).toBe("in 3 days");
  });

  it("says now for the present", () => {
    expect(formatRelative(now / 1000, "en", now)).toBe("now");
  });
});

describe("formatDuration", () => {
  it("shows the two largest units", () => {
    expect(formatDuration(3 * 86_400 + 4 * 3600 + 5 * 60, "en")).toBe("3 days 4 hr");
  });

  it("falls back to seconds", () => {
    expect(formatDuration(42, "en")).toBe("42 sec");
  });
});

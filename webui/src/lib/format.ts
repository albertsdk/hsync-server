// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

// Locale-aware formatting through Intl only: no date or number library.

const UNITS = ["byte", "kilobyte", "megabyte", "gigabyte", "terabyte", "petabyte"] as const;

/**
 * Bytes in binary multiples (1 KB = 1024 bytes, as the server docs count), with
 * the unit symbols of the locale: "1,5 Go" in French, "1,5 ГБ" in Russian.
 */
export function formatBytes(bytes: number, locale: string): string {
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const digits = unit === 0 || value >= 100 ? 0 : 1;
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit: UNITS[unit],
    unitDisplay: "short",
    maximumFractionDigits: digits,
  }).format(value);
}

const RELATIVE_STEPS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["second", 60],
  ["minute", 60],
  ["hour", 24],
  ["day", 30],
  ["month", 12],
  ["year", Number.POSITIVE_INFINITY],
];

/** "3 minutes ago", "in 2 days": *unixSeconds* relative to *nowMs*. */
export function formatRelative(unixSeconds: number, locale: string, nowMs = Date.now()): string {
  let delta = unixSeconds - nowMs / 1000;
  const formatter = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
  for (const [unit, size] of RELATIVE_STEPS) {
    // Round half away from zero, so past and future read alike.
    if (Math.abs(delta) < size) return formatter.format(Math.sign(delta) * Math.round(Math.abs(delta)), unit);
    delta /= size;
  }
  return formatter.format(Math.round(delta), "year");
}

/** Absolute date and time, for tooltips next to a relative time. */
export function formatDateTime(unixSeconds: number, locale: string): string {
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(unixSeconds * 1000),
  );
}

/** A duration such as an uptime: the two largest units ("3 d 4 h"). */
export function formatDuration(seconds: number, locale: string): string {
  const parts: [number, Intl.NumberFormatOptions["unit"]][] = [
    [Math.floor(seconds / 86400), "day"],
    [Math.floor((seconds % 86400) / 3600), "hour"],
    [Math.floor((seconds % 3600) / 60), "minute"],
  ];
  const shown = parts.filter(([value]) => value > 0).slice(0, 2);
  if (shown.length === 0) shown.push([Math.floor(seconds), "second"]);
  return shown
    .map(([value, unit]) =>
      new Intl.NumberFormat(locale, { style: "unit", unit, unitDisplay: "short" }).format(value),
    )
    .join(" ");
}

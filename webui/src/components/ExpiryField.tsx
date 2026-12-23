// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { useId } from "react";

import { useI18n } from "../i18n";
import { Field, Input } from "./ui/field";

export type ExpiryMode = "never" | "days" | "date";

/** A key expiry being edited: never, after some days, or at the end of a day. */
export interface Expiry {
  mode: ExpiryMode;
  days: string;
  /** A local calendar day, YYYY-MM-DD (what <input type="date"> holds). */
  date: string;
}

/** What the API takes: an RFC 3339 instant, a number of days, or neither. */
export interface ExpiryBody {
  expires_at: string | null;
  valid_days: number | null;
}

function localDay(date: Date): string {
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** The last instant of a local calendar day, or null when *day* is not one. */
function endOfDay(day: string): Date | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return null;
  const end = new Date(`${day}T23:59:59`);
  return Number.isNaN(end.getTime()) ? null : end;
}

/** The editor's state for a key that expires at *unix* (null: never). */
export function expiryOf(unix: number | null | undefined, nowMs = Date.now()): Expiry {
  if (unix == null || unix * 1000 <= nowMs) return { mode: "never", days: "", date: "" };
  return { mode: "date", days: "", date: localDay(new Date(unix * 1000)) };
}

/** Why *expiry* cannot be sent, as a message key, or null when it can. */
export function expiryError(expiry: Expiry, nowMs = Date.now()) {
  if (expiry.mode === "days") {
    const days = Number(expiry.days.trim());
    return expiry.days.trim() && Number.isInteger(days) && days >= 1 ? null : ("accounts.expiry.invalidDays" as const);
  }
  if (expiry.mode === "date") {
    // A key that would expire today is a typo more often than a plan.
    const valid = endOfDay(expiry.date) !== null && expiry.date > localDay(new Date(nowMs));
    return valid ? null : ("accounts.expiry.invalidDate" as const);
  }
  return null;
}

/** The request fields for a valid *expiry*. */
export function expiryBody(expiry: Expiry): ExpiryBody {
  if (expiry.mode === "days") return { expires_at: null, valid_days: Number(expiry.days.trim()) };
  if (expiry.mode === "date") return { expires_at: endOfDay(expiry.date)!.toISOString(), valid_days: null };
  return { expires_at: null, valid_days: null };
}

const MODES: readonly ExpiryMode[] = ["never", "days", "date"];
const MODE_LABELS = {
  never: "accounts.expiry.never",
  days: "accounts.expiry.days",
  date: "accounts.expiry.date",
} as const;

/** Never, after N days or on a day: the one control every key expiry uses. */
export function ExpiryField({ value, onChange }: { value: Expiry; onChange: (next: Expiry) => void }) {
  const { t } = useI18n();
  const name = useId();
  const error = expiryError(value);
  return (
    <fieldset className="space-y-3">
      <legend className="text-sm font-medium">{t("accounts.expiry")}</legend>
      <div className="flex flex-wrap gap-x-4 gap-y-2">
        {MODES.map((mode) => (
          <label key={mode} className="flex items-center gap-2 text-sm">
            <input
              type="radio"
              name={name}
              className="size-4 accent-brand-600"
              checked={value.mode === mode}
              onChange={() => onChange({ ...value, mode })}
            />
            {t(MODE_LABELS[mode])}
          </label>
        ))}
      </div>
      {value.mode === "days" ? (
        <Field label={t("accounts.expiry.daysLabel")} error={value.days.trim() && error ? t(error) : null}>
          {({ id, describedBy, invalid }) => (
            <Input
              id={id}
              inputMode="numeric"
              required
              aria-describedby={describedBy}
              aria-invalid={invalid || undefined}
              value={value.days}
              onChange={(event) => onChange({ ...value, days: event.target.value })}
            />
          )}
        </Field>
      ) : null}
      {value.mode === "date" ? (
        <Field
          label={t("accounts.expiry.dateLabel")}
          hint={t("accounts.expiry.dateHint")}
          error={value.date && error ? t(error) : null}
        >
          {({ id, describedBy, invalid }) => (
            <Input
              id={id}
              type="date"
              required
              min={localDay(new Date(Date.now() + 86_400_000))}
              aria-describedby={describedBy}
              aria-invalid={invalid || undefined}
              value={value.date}
              onChange={(event) => onChange({ ...value, date: event.target.value })}
            />
          )}
        </Field>
      ) : null}
    </fieldset>
  );
}

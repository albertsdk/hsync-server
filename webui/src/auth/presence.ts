// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

// Whether the operator is at the console, as opposed to the page refreshing
// itself. The moment of the last input is shared through localStorage, so
// using one tab keeps the session alive for the others too.

const STORAGE_KEY = "hsync-admin-activity";
/** Past this long without input, the page's own requests are background ones. */
export const AWAY_AFTER_MS = 60_000;
// Writing storage on every pointer move would be wasteful: a few seconds of
// precision is plenty against a 30-minute idle lifetime.
const SHARE_EVERY_MS = 5_000;

let lastInput = Date.now();
let lastShared = 0;

function storedActivity(): number {
  try {
    const stored = Number(localStorage.getItem(STORAGE_KEY));
    return Number.isFinite(stored) ? stored : 0;
  } catch {
    return 0;
  }
}

/** Record operator input (pointer, keyboard, wheel, focus) at *now*. */
export function markActivity(now = Date.now()): void {
  lastInput = Math.max(lastInput, now);
  if (now - lastShared < SHARE_EVERY_MS) return;
  lastShared = now;
  try {
    localStorage.setItem(STORAGE_KEY, String(now));
  } catch {
    // Storage refused (private mode, quota): this tab still counts on its own.
  }
}

/** The last operator input in any of the console's tabs. */
export function lastActivity(): number {
  return Math.max(lastInput, storedActivity());
}

/** True when nobody has used the console for AWAY_AFTER_MS. */
export function isAway(now = Date.now()): boolean {
  return now - lastActivity() > AWAY_AFTER_MS;
}

/** Input events that mean someone is at the console. */
export const ACTIVITY_EVENTS = ["pointerdown", "pointermove", "keydown", "wheel", "touchstart", "focus"] as const;

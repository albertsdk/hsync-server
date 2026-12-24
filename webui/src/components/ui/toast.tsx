// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { CheckCircle2, XCircle } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode, RefObject } from "react";
import { createPortal } from "react-dom";

import { useI18n } from "../../i18n";

type ToastTone = "success" | "error";

interface ToastItem {
  id: number;
  tone: ToastTone;
  message: string;
}

interface Toaster {
  success: (message: string) => void;
  error: (message: string) => void;
}

const ToastContext = createContext<Toaster | null>(null);
type RegisterHost = (element: HTMLElement) => () => void;
const ToastHostContext = createContext<RegisterHost | null>(null);
const TOAST_MS = 5000;

/**
 * Transient notices in a polite live region; errors stay until dismissed.
 *
 * A modal <dialog> makes the rest of the page inert: a notice rendered there
 * would sit dimmed under the backdrop, could not be dismissed and would not be
 * announced. So the notices render inside the topmost open modal, which
 * registers itself with useToastHost.
 */
export function ToastProvider({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const [items, setItems] = useState<ToastItem[]>([]);
  const [hosts, setHosts] = useState<HTMLElement[]>([]);
  const nextId = useRef(1);

  const registerHost = useCallback<RegisterHost>((element) => {
    setHosts((current) => [...current, element]);
    return () => setHosts((current) => current.filter((host) => host !== element));
  }, []);

  const dismiss = useCallback((id: number) => {
    setItems((current) => current.filter((item) => item.id !== id));
  }, []);

  const push = useCallback(
    (tone: ToastTone, message: string) => {
      const id = nextId.current++;
      setItems((current) => [...current, { id, tone, message }]);
      if (tone === "success") setTimeout(() => dismiss(id), TOAST_MS);
    },
    [dismiss],
  );

  const toaster = useMemo<Toaster>(
    () => ({
      success: (message) => push("success", message),
      error: (message) => push("error", message),
    }),
    [push],
  );

  const host = hosts.at(-1);
  const region = (
    <div
      aria-live="polite"
      className="pointer-events-none fixed inset-x-0 bottom-0 z-50 flex flex-col items-center gap-2 p-4 sm:items-end"
    >
      {items.map((item) => (
        <div
          key={item.id}
          role={item.tone === "error" ? "alert" : "status"}
          className="pointer-events-auto flex w-full max-w-sm items-start gap-3 rounded-lg bg-white p-3 text-sm shadow-lg ring-1 ring-zinc-200 dark:bg-zinc-900 dark:ring-zinc-800"
        >
          {item.tone === "success" ? (
            <CheckCircle2 aria-hidden className="size-5 shrink-0 text-brand-600" />
          ) : (
            <XCircle aria-hidden className="size-5 shrink-0 text-red-600" />
          )}
          <p className="flex-1">{item.message}</p>
          <button
            type="button"
            onClick={() => dismiss(item.id)}
            className="text-xs text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-100"
          >
            ✕<span className="sr-only">{t("common.close")}</span>
          </button>
        </div>
      ))}
    </div>
  );

  return (
    <ToastContext.Provider value={toaster}>
      <ToastHostContext.Provider value={registerHost}>
        {children}
        {host ? createPortal(region, host) : region}
      </ToastHostContext.Provider>
    </ToastContext.Provider>
  );
}

/** While *active*, show the notices inside *ref*: a modal dialog that is open. */
export function useToastHost(ref: RefObject<HTMLElement | null>, active: boolean): void {
  const register = useContext(ToastHostContext);
  useEffect(() => {
    const element = ref.current;
    if (!register || !active || !element) return undefined;
    return register(element);
  }, [register, active, ref]);
}

export function useToast(): Toaster {
  const context = useContext(ToastContext);
  if (!context) throw new Error("useToast outside ToastProvider");
  return context;
}

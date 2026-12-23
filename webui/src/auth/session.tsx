// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

import {
  api,
  lastForegroundRequestAt,
  setCsrfToken,
  setSessionLostHandler,
  toApiError,
  type Schemas,
} from "../api/client";
import { useToast } from "../components/ui/toast";
import { useI18n } from "../i18n";
import { ACTIVITY_EVENTS, lastActivity, markActivity } from "./presence";

export type SessionInfo = Schemas["SessionInfo"];

type SessionState =
  | { status: "checking" }
  | { status: "signedOut"; expired: boolean }
  | { status: "signedIn"; session: SessionInfo };

interface Session {
  state: SessionState;
  login: (token: string) => Promise<void>;
  logout: () => Promise<void>;
}

const SessionContext = createContext<Session | null>(null);

// How often the page checks whether the operator has been away too long.
const IDLE_CHECK_MS = 15_000;
// A page that sends nothing on its own still tells the server, this often, that
// the operator is using it, so reading a long list does not end the session.
const KEEPALIVE_MS = 5 * 60_000;

/**
 * The console session (ADR-0067). The token is sent once, in the login body,
 * and only kept for that call: the server answers with an HttpOnly cookie and a
 * CSRF token, which lives in memory only. A reload recovers both from
 * GET /admin/session.
 */
export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const { t } = useI18n();
  const [state, setState] = useState<SessionState>({ status: "checking" });

  const signIn = useCallback((session: SessionInfo) => {
    markActivity();
    setCsrfToken(session.csrf_token);
    setState({ status: "signedIn", session });
  }, []);

  const signOut = useCallback(
    (expired: boolean) => {
      setCsrfToken(null);
      queryClient.clear();
      setState({ status: "signedOut", expired });
    },
    [queryClient],
  );

  useEffect(() => {
    setSessionLostHandler(() => signOut(true));
    let cancelled = false;
    api
      .GET("/api/v1/admin/session")
      .then(({ data }) => {
        if (cancelled) return;
        if (data) signIn(data);
        else signOut(false);
      })
      .catch(() => {
        // Unreachable server: show the sign-in form, which reports its own errors.
        if (!cancelled) signOut(false);
      });
    return () => {
      cancelled = true;
    };
  }, [signIn, signOut]);

  // The idle lifetime counts the operator's absence, not the page's silence:
  // the views refresh on their own (as background requests, which the server
  // does not count), so the page ends the session itself once nobody has used
  // the console for the idle lifetime.
  const idleSeconds = state.status === "signedIn" ? state.session.idle_timeout_seconds : null;
  useEffect(() => {
    if (idleSeconds === null) return undefined;
    let lastPing = 0;
    const onInput = () => {
      const now = Date.now();
      markActivity(now);
      if (now - Math.max(lastForegroundRequestAt(), lastPing) > KEEPALIVE_MS) {
        lastPing = now;
        void api.GET("/api/v1/admin/session").catch(() => undefined);
      }
    };
    const check = () => {
      if (Date.now() - lastActivity() < idleSeconds * 1000) return;
      window.clearInterval(timer);
      void api
        .DELETE("/api/v1/admin/session")
        .catch(() => undefined)
        .finally(() => signOut(true));
    };
    for (const name of ACTIVITY_EVENTS) window.addEventListener(name, onInput, { capture: true, passive: true });
    const timer = window.setInterval(check, IDLE_CHECK_MS);
    return () => {
      window.clearInterval(timer);
      for (const name of ACTIVITY_EVENTS) window.removeEventListener(name, onInput, { capture: true });
    };
  }, [idleSeconds, signOut]);

  const login = useCallback(
    async (token: string) => {
      const { data, error, response } = await api.POST("/api/v1/admin/session", {
        body: { token },
      });
      if (!data) throw toApiError(response.status, error);
      signIn(data);
    },
    [signIn],
  );

  const logout = useCallback(async () => {
    try {
      const { response } = await api.DELETE("/api/v1/admin/session");
      // 401: the session had already ended, which is what was asked.
      if (!response.ok && response.status !== 401) throw toApiError(response.status, null);
    } catch {
      // The session may still be live on the server: say so rather than
      // pretend the operator is signed out.
      toast.error(t("session.logoutFailed"));
      return;
    }
    signOut(false);
  }, [signOut, toast, t]);

  const value = useMemo(() => ({ state, login, logout }), [state, login, logout]);
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): Session {
  const context = useContext(SessionContext);
  if (!context) throw new Error("useSession outside SessionProvider");
  return context;
}

/** The signed-in session; only valid inside the authenticated layout. */
export function useSignedIn(): SessionInfo {
  const { state } = useSession();
  if (state.status !== "signedIn") throw new Error("useSignedIn while signed out");
  return state.session;
}

// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

import {
  api,
  setCsrfToken,
  setSessionLostHandler,
  toApiError,
  type Schemas,
} from "../api/client";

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

/**
 * The console session (ADR-0067). The token is sent once, in the login body,
 * and only kept for that call: the server answers with an HttpOnly cookie and a
 * CSRF token, which lives in memory only. A reload recovers both from
 * GET /admin/session.
 */
export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [state, setState] = useState<SessionState>({ status: "checking" });

  const signIn = useCallback((session: SessionInfo) => {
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
    await api.DELETE("/api/v1/admin/session");
    signOut(false);
  }, [signOut]);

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

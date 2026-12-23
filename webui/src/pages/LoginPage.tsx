// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { KeyRound } from "lucide-react";
import { useState } from "react";
import type { FormEvent } from "react";

import { ApiError } from "../api/client";
import { useSession } from "../auth/session";
import { Logo, RichText } from "../components/common";
import { Button } from "../components/ui/button";
import { Field, Input } from "../components/ui/field";
import { Card } from "../components/ui/surface";
import { useI18n } from "../i18n";
import type { MessageKey } from "../i18n/en";

// Mirrors hsync_server.auth_store.credentials.BUILTIN_ADMIN_ID.
const BUILTIN_ADMIN_ID = "HsyncAdminBuiltinId01";
const ADMIN_KEY = /^[0-9a-f]{64}$/;

/**
 * The token to sign in with. A package install leaves the operator with the
 * built-in admin's HSYNC_ADMIN_KEY, not a token: that key, alone or as its
 * env-file line, is completed into the built-in admin's token, which carries
 * the same secret.
 */
export function toToken(input: string): string {
  const value = input.trim().replace(/^HSYNC_ADMIN_KEY=/, "").trim();
  return ADMIN_KEY.test(value) ? `hs_${BUILTIN_ADMIN_ID}_${value}` : value;
}

function loginError(error: unknown): MessageKey {
  if (error instanceof ApiError) {
    if (error.status === 401) return "login.invalid";
    if (error.status === 403) return "login.forbidden";
    if (error.status === 429) return "login.rateLimited";
  }
  return "common.unexpectedError";
}

export function LoginPage({ expired }: { expired: boolean }) {
  const { t } = useI18n();
  const { login } = useSession();
  const [token, setToken] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<MessageKey | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      await login(toToken(token));
    } catch (failure) {
      setError(loginError(failure));
    } finally {
      // The token is needed for this one request only: never keep it around.
      setToken("");
      setPending(false);
    }
  };

  return (
    <main className="flex min-h-dvh items-center justify-center p-4">
      <Card className="w-full max-w-md p-8">
        <Logo className="mb-6 h-9" />
        <h1 className="text-xl font-semibold tracking-tight">{t("login.title")}</h1>
        <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">{t("login.subtitle")}</p>
        {expired && !error ? (
          <p role="status" className="mt-4 rounded-md bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">
            {t("login.expired")}
          </p>
        ) : null}
        {globalThis.isSecureContext === false ? (
          // The session cookie is Secure: over plain HTTP the browser would
          // drop it and the sign-in would silently start over.
          <p role="alert" className="mt-4 rounded-md bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">
            <RichText text={t("login.insecure", { port: globalThis.location?.port || "9753" })} />
          </p>
        ) : null}
        <form className="mt-6 space-y-4" onSubmit={(event) => void submit(event)}>
          <Field label={t("login.token")} hint={t("login.tokenHint")} error={error ? t(error) : null}>
            {({ id, describedBy, invalid }) => (
              <Input
                id={id}
                type="password"
                autoComplete="off"
                spellCheck={false}
                required
                autoFocus
                aria-describedby={describedBy}
                aria-invalid={invalid || undefined}
                placeholder="hs_… / HSYNC_ADMIN_KEY"
                value={token}
                onChange={(event) => setToken(event.target.value)}
                className="font-mono"
              />
            )}
          </Field>
          <Button type="submit" variant="primary" className="w-full" loading={pending} disabled={!token.trim()}>
            <KeyRound aria-hidden className="size-4" />
            {t("login.submit")}
          </Button>
        </form>
      </Card>
    </main>
  );
}

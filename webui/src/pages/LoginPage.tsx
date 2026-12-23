// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { KeyRound } from "lucide-react";
import { useState } from "react";
import type { FormEvent } from "react";

import { ApiError } from "../api/client";
import { useSession } from "../auth/session";
import { Logo } from "../components/common";
import { Button } from "../components/ui/button";
import { Field, Input } from "../components/ui/field";
import { Card } from "../components/ui/surface";
import { useI18n } from "../i18n";
import type { MessageKey } from "../i18n/en";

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
      await login(token.trim());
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
        <Logo className="mb-6 h-7" />
        <h1 className="text-xl font-semibold tracking-tight">{t("login.title")}</h1>
        <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">{t("login.subtitle")}</p>
        {expired && !error ? (
          <p role="status" className="mt-4 rounded-md bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">
            {t("login.expired")}
          </p>
        ) : null}
        <form className="mt-6 space-y-4" onSubmit={(event) => void submit(event)}>
          <Field label={t("login.token")} error={error ? t(error) : null}>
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
                placeholder="hs_…"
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

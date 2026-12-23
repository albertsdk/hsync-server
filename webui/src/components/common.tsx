// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { Check, Copy, TriangleAlert } from "lucide-react";
import { useState } from "react";
import type { ReactNode } from "react";

import { useI18n } from "../i18n";
import { formatDateTime, formatRelative } from "../lib/format";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";
import { Field, Input } from "./ui/field";
import { useToast } from "./ui/toast";

/** "3 minutes ago", with the exact moment on hover and for screen readers. */
export function RelativeTime({ unix }: { unix: number | null | undefined }) {
  const { t, language } = useI18n();
  if (unix == null) return <span className="text-zinc-500">{t("common.never")}</span>;
  const exact = formatDateTime(unix, language);
  return (
    <time dateTime={new Date(unix * 1000).toISOString()} title={exact}>
      {formatRelative(unix, language)}
    </time>
  );
}

/** A message whose `backticked` parts are commands: those render as code. */
export function RichText({ text }: { text: string }) {
  return (
    <>
      {text.split("`").map((part, index) =>
        index % 2 === 1 ? (
          <code key={index} className="rounded bg-zinc-900/5 px-1 font-mono text-[0.9em] dark:bg-white/10">
            {part}
          </code>
        ) : (
          part
        ),
      )}
    </>
  );
}

/** The HSYNC mark and wordmark; the wordmark follows the text colour. */
export function Logo({ className = "h-6" }: { className?: string }) {
  return (
    <svg viewBox="0 0 1544 512" role="img" aria-label="HSYNC" className={className}>
      <g transform="translate(-68,0)" fill="#16A34A">
        <rect x="80" y="148" width="280" height="88" rx="44" />
        <rect x="152" y="276" width="280" height="88" rx="44" />
      </g>
      <g
        transform="translate(424,0)"
        stroke="currentColor"
        fill="none"
        strokeWidth="40"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d="M64,168 V344 M208,168 V344 M64,256 H208" />
        <path d="M440,168 L296,168 L296,256 L440,256 L440,344 L296,344" />
        <path d="M512,168 L584,256 L656,168 M584,256 L584,344" />
        <path d="M728,344 L728,168 L872,344 L872,168" />
        <path d="M1088,168 L944,168 L944,344 L1088,344" />
      </g>
    </svg>
  );
}

interface ConfirmProps {
  open: boolean;
  title: string;
  body: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  /** When set, the operator must type this value to enable the action. */
  typedConfirmation?: string;
  pending?: boolean;
  onConfirm: () => void;
  onClose: () => void;
  children?: ReactNode;
}

export function ConfirmDialog({
  open,
  title,
  body,
  confirmLabel,
  danger = false,
  typedConfirmation,
  pending = false,
  onConfirm,
  onClose,
  children,
}: ConfirmProps) {
  const { t } = useI18n();
  const [typed, setTyped] = useState("");
  const armed = typedConfirmation === undefined || typed === typedConfirmation;
  const close = () => {
    setTyped("");
    onClose();
  };
  return (
    <Dialog
      open={open}
      onClose={close}
      title={title}
      description={body}
      onSubmit={() => armed && onConfirm()}
      footer={
        <>
          <Button onClick={close}>{t("common.cancel")}</Button>
          <Button type="submit" variant={danger ? "danger" : "primary"} disabled={!armed} loading={pending}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      {children}
      {typedConfirmation !== undefined ? (
        <Field label={t("common.typeToConfirm", { value: typedConfirmation })}>
          {({ id, describedBy }) => (
            <Input
              id={id}
              aria-describedby={describedBy}
              autoComplete="off"
              spellCheck={false}
              value={typed}
              onChange={(event) => setTyped(event.target.value)}
            />
          )}
        </Field>
      ) : null}
    </Dialog>
  );
}

/**
 * Copy *text* to the clipboard, then call *onCopied*; a refusal (permission,
 * no clipboard) is reported, since the operator would otherwise paste nothing.
 */
export function useCopy(text: string, onCopied: () => void): () => void {
  const { t } = useI18n();
  const toast = useToast();
  return () => {
    const clipboard = globalThis.navigator?.clipboard;
    if (!clipboard) {
      toast.error(t("common.copyFailed"));
      return;
    }
    clipboard.writeText(text).then(onCopied, () => toast.error(t("common.copyFailed")));
  };
}

/** A secret shown once, with a copy button and a warning that it cannot be recovered. */
export function TokenReveal({
  open,
  title,
  token,
  onClose,
}: {
  open: boolean;
  title: string;
  token: string;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);
  const copy = useCopy(token, () => setCopied(true));
  const close = () => {
    setCopied(false);
    onClose();
  };
  return (
    <Dialog
      open={open}
      onClose={close}
      title={title}
      // Shown once: only "I have saved it" closes it, never a stray Escape.
      dismissible={false}
      footer={
        <Button variant="primary" onClick={close}>
          {t("accounts.token.done")}
        </Button>
      }
    >
      <p className="flex gap-2 rounded-md bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">
        <TriangleAlert aria-hidden className="size-5 shrink-0" />
        {t("accounts.token.warning")}
      </p>
      <div className="flex items-center gap-2">
        <code className="min-w-0 flex-1 break-all rounded-md bg-zinc-100 p-2 font-mono text-xs dark:bg-zinc-800">
          {token}
        </code>
        <Button onClick={copy} aria-live="polite">
          {copied ? <Check aria-hidden className="size-4" /> : <Copy aria-hidden className="size-4" />}
          {copied ? t("common.copied") : t("common.copy")}
        </Button>
      </div>
    </Dialog>
  );
}

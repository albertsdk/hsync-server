// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { Link } from "react-router";

import { useI18n } from "../i18n";

export function NotFoundPage() {
  const { t } = useI18n();
  return (
    <div className="py-16 text-center">
      <h1 className="text-2xl font-semibold">{t("notFound.title")}</h1>
      <Link to="/" className="mt-4 inline-block text-sm text-brand-700 hover:underline dark:text-brand-500">
        {t("notFound.back")}
      </Link>
    </div>
  );
}

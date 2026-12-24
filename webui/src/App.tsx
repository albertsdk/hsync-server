// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { Route, Routes } from "react-router";

import { useSession } from "./auth/session";
import { Layout } from "./components/Layout";
import { LoadingState } from "./components/ui/states";
import { AccountsPage } from "./pages/AccountsPage";
import { AuditPage } from "./pages/AuditPage";
import { BucketDetailPage } from "./pages/BucketDetailPage";
import { BucketsPage } from "./pages/BucketsPage";
import { ConnectionsPage } from "./pages/ConnectionsPage";
import { DashboardPage } from "./pages/DashboardPage";
import { LoginPage } from "./pages/LoginPage";
import { MaintenancePage } from "./pages/MaintenancePage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { SettingsPage } from "./pages/SettingsPage";

export function App() {
  const { state } = useSession();
  if (state.status === "checking") return <LoadingState />;
  if (state.status === "signedOut") return <LoginPage expired={state.expired} />;
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<DashboardPage />} />
        <Route path="accounts" element={<AccountsPage />} />
        <Route path="buckets" element={<BucketsPage />} />
        <Route path="buckets/:bucket" element={<BucketDetailPage />} />
        <Route path="connections" element={<ConnectionsPage />} />
        <Route path="maintenance" element={<MaintenancePage />} />
        <Route path="audit" element={<AuditPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="settings/:section" element={<SettingsPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}

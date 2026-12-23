// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { json } from "../test/fetch";
import { renderAt, sent, serve, SESSION } from "../test/harness";
import { toToken } from "./LoginPage";

const KEY = "0123456789abcdef".repeat(4);

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("toToken", () => {
  it("completes the built-in admin key into its token", () => {
    expect(toToken(KEY)).toBe(`hs_HsyncAdminBuiltinId01_${KEY}`);
    expect(toToken(`  HSYNC_ADMIN_KEY=${KEY}\n`)).toBe(`hs_HsyncAdminBuiltinId01_${KEY}`);
  });

  it("leaves a token, or anything else, as typed", () => {
    expect(toToken(" hs_abc_def ")).toBe("hs_abc_def");
    expect(toToken(KEY.toUpperCase())).toBe(KEY.toUpperCase());
  });
});

describe("sign-in", () => {
  function serveSignedOut() {
    serve({
      "GET /api/v1/admin/session": () => json({ detail: "Not authenticated" }, 401),
      "POST /api/v1/admin/session": () => json(SESSION, 201),
    });
  }

  it("accepts the HSYNC_ADMIN_KEY of a package install", async () => {
    serveSignedOut();
    renderAt();
    await userEvent.type(await screen.findByLabelText("Admin token"), KEY);
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeInTheDocument();
    const [request] = sent("POST /api/v1/admin/session");
    expect(await request!.json()).toEqual({ token: `hs_HsyncAdminBuiltinId01_${KEY}` });
  });

  it("warns before sign-in when the page is not a secure context", async () => {
    vi.stubGlobal("isSecureContext", false);
    serveSignedOut();
    renderAt();
    const warning = await screen.findByRole("alert");
    expect(warning).toHaveTextContent("not served over HTTPS");
    expect(warning.querySelector("code")).toHaveTextContent(/^ssh -L \d+:127\.0\.0\.1:\d+ user@server$/);
  });

  it("says nothing about HTTPS in a secure context", async () => {
    vi.stubGlobal("isSecureContext", true);
    serveSignedOut();
    renderAt();
    await screen.findByLabelText("Admin token");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { afterEach, describe, expect, it, vi } from "vitest";

import { json } from "../test/fetch";
import { fetchMock } from "../test/harness";

import { AWAY_AFTER_MS, lastActivity, markActivity } from "../auth/presence";
import {
  api,
  ApiError,
  BACKGROUND_HEADER,
  CSRF_HEADER,
  lastForegroundRequestAt,
  setCsrfToken, setSessionLostHandler, toApiError, unwrap } from "./client";

afterEach(() => {
  vi.useRealTimers();
  fetchMock.mockReset();
  setCsrfToken(null);
  setSessionLostHandler(() => undefined);
});

const lastRequest = () => fetchMock.mock.calls.at(-1)![0];

describe("CSRF header", () => {
  it("rides on unsafe methods", async () => {
    setCsrfToken("csrf-1");
    fetchMock.mockResolvedValue(json({}, 201));
    await api.POST("/api/v1/admin/clients", { body: { name: "ops" } });
    expect(lastRequest().headers.get(CSRF_HEADER)).toBe("csrf-1");
  });

  it("is not sent on reads", async () => {
    setCsrfToken("csrf-1");
    fetchMock.mockResolvedValue(json([]));
    await api.GET("/api/v1/admin/clients");
    expect(lastRequest().headers.has(CSRF_HEADER)).toBe(false);
  });

  it("is not sent when signed out", async () => {
    fetchMock.mockResolvedValue(json({}, 401));
    await api.DELETE("/api/v1/admin/session");
    expect(lastRequest().headers.has(CSRF_HEADER)).toBe(false);
  });
});

describe("lost session", () => {
  it("is reported on a 401 from any other route", async () => {
    const lost = vi.fn();
    setSessionLostHandler(lost);
    fetchMock.mockResolvedValue(json({ detail: "Not authenticated" }, 401));
    await api.GET("/api/v1/admin/clients");
    expect(lost).toHaveBeenCalledOnce();
  });

  it("is not reported for a refused login", async () => {
    const lost = vi.fn();
    setSessionLostHandler(lost);
    fetchMock.mockResolvedValue(json({ detail: "Invalid token" }, 401));
    await api.POST("/api/v1/admin/session", { body: { token: "bad" } });
    expect(lost).not.toHaveBeenCalled();
  });
});

describe("errors", () => {
  it("keep the server's HSYNC code and message", () => {
    const error = toApiError(409, { error: "HSYNC-E409", message: "Bucket exists" });
    expect(error).toMatchObject({ status: 409, code: "HSYNC-E409", message: "Bucket exists" });
  });

  it("read FastAPI's detail", () => {
    expect(toApiError(404, { detail: "Not found" })).toMatchObject({ code: null, message: "Not found" });
  });

  it("fall back to the status", () => {
    expect(toApiError(502, "Bad gateway").message).toBe("HTTP 502");
  });

  it("are thrown by unwrap", async () => {
    fetchMock.mockResolvedValue(json({ detail: "Forbidden" }, 403));
    await expect(unwrap(api.GET("/api/v1/admin/clients"))).rejects.toBeInstanceOf(ApiError);
  });
});

describe("background requests", () => {
  it("are marked once nobody has used the console for a minute", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    fetchMock.mockImplementation(async () => json([]));
    markActivity();
    await api.GET("/api/v1/admin/clients");
    expect(lastRequest().headers.has(BACKGROUND_HEADER)).toBe(false);
    const foreground = lastForegroundRequestAt();

    vi.setSystemTime(Date.now() + AWAY_AFTER_MS + 1_000);
    await api.GET("/api/v1/admin/clients");
    expect(lastRequest().headers.get(BACKGROUND_HEADER)).toBe("1");
    expect(lastForegroundRequestAt()).toBe(foreground);

    markActivity();
    await api.GET("/api/v1/admin/clients");
    expect(lastRequest().headers.has(BACKGROUND_HEADER)).toBe(false);
  });

  it("count input in another tab of the console", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(Date.now() + 10 * AWAY_AFTER_MS);
    localStorage.setItem("hsync-admin-activity", String(Date.now()));
    expect(lastActivity()).toBe(Date.now());
  });
});

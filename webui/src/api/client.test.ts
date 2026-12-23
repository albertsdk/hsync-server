// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { afterEach, describe, expect, it, vi } from "vitest";

import { json } from "../test/fetch";

const fetchMock = vi.hoisted(() => {
  const mock = vi.fn<(request: Request) => Promise<Response>>();
  globalThis.fetch = mock as unknown as typeof fetch;
  return mock;
});

import { api, ApiError, CSRF_HEADER, setCsrfToken, setSessionLostHandler, toApiError, unwrap } from "./client";

afterEach(() => {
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

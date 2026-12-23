// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { json } from "../test/fetch";
import { renderAt, serve } from "../test/harness";
import { niceBytesCeiling, niceCeiling, segments } from "./ActivityChart";

describe("niceCeiling", () => {
  it.each([
    [0, 1],
    [0.4, 0.5],
    [1, 1],
    [3, 5],
    [7, 10],
    [12, 20],
    [480, 500],
    [5_000_000_000, 5_000_000_000],
  ])("%d rounds up to %d", (value, expected) => {
    expect(niceCeiling(value)).toBe(expected);
  });
});

describe("niceBytesCeiling", () => {
  it.each([
    [0, 1],
    [700, 1000],
    [1536, 2 * 1024],
    [40 * 1024 ** 3, 50 * 1024 ** 3],
    [3 * 1024 ** 4, 5 * 1024 ** 4],
  ])("%d rounds up to %d", (value, expected) => {
    expect(niceBytesCeiling(value)).toBe(expected);
  });
});

describe("segments", () => {
  it("breaks the line at a missing value", () => {
    const runs = segments([
      { at: 1, value: 1 },
      { at: 2, value: null },
      { at: 3, value: 3 },
      { at: 4, value: 4 },
    ]);
    expect(runs.map((run) => run.map((p) => p.at))).toEqual([[1], [3, 4]]);
  });
});

const sample = (at: number, connections: number) => ({
  at,
  connections,
  requests: 10,
  errors: 0,
  free_bytes: 2 * 1024 ** 3,
});

describe("activity on the dashboard", () => {
  it("waits for two samples before drawing", async () => {
    serve({ "GET /api/v1/admin/activity": () => json({ interval_seconds: 30, samples: [sample(1_700_000_000, 1)] }) });
    renderAt("/");
    expect(await screen.findByText(/Collecting data/)).toBeInTheDocument();
  });

  it("draws one chart per measure, readable from the keyboard and as a table", async () => {
    serve({
      "GET /api/v1/admin/activity": () =>
        json({ interval_seconds: 30, samples: [sample(1_700_000_000, 1), sample(1_700_000_030, 4)] }),
    });
    const user = userEvent.setup();
    renderAt("/");
    const chart = await screen.findByRole("img", { name: "Live connections" });
    const section = within(screen.getByRole("region", { name: "Last hour" }));
    expect(section.getAllByRole("img")).toHaveLength(4);

    // The latest value leads the card; requests are per minute (10 per 30 s).
    expect(section.getByText("Sync requests / min").nextElementSibling).toHaveTextContent("20");

    chart.focus();
    fireEvent.keyDown(chart, { key: "ArrowLeft" });
    expect(chart.getAttribute("aria-label")).toMatch(/^Live connections: 1 · /);

    await user.click(section.getByRole("button", { name: "Table" }));
    const rows = section.getAllByRole("row");
    expect(rows).toHaveLength(3); // header + two samples, newest first
    expect(within(rows[1]!).getAllByRole("cell")[1]).toHaveTextContent("4");
    expect(within(rows[1]!).getAllByRole("cell")[4]).toHaveTextContent("2 GB");
  });
});

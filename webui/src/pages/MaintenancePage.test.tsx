// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { json } from "../test/fetch";
import { renderAt, sent, serve } from "../test/harness";
import { wholeNumber } from "./MaintenancePage";

const CONFLICTS = "POST /api/v1/admin/maintenance/prune-conflicts";
const BACKUPS = "POST /api/v1/admin/maintenance/prune-backups";
const HISTORY = "POST /api/v1/admin/maintenance/prune-history";

const body = async (request: Request | undefined) => (await request!.clone().json()) as Record<string, unknown>;

function section(title: string) {
  return within(screen.getByRole("heading", { name: title }).parentElement!);
}

describe("wholeNumber", () => {
  it.each([
    ["", undefined],
    [" 7 ", 7],
    ["0", 0],
    ["-1", Number.NaN],
    ["1.5", Number.NaN],
    ["abc", Number.NaN],
  ])("%j reads %s", (input, expected) => {
    expect(wholeNumber(input)).toEqual(expected);
  });
});

describe("conflict copies", () => {
  it("previews with a dry run, then deletes the same criteria", async () => {
    serve({
      "GET /api/v1/admin/buckets": () =>
        json({ buckets: [{ name: "photos", on_disk: true, members: [], owner: null }] }),
      [CONFLICTS]: async (request) => {
        const { dry_run } = (await request.clone().json()) as { dry_run: boolean };
        return json({ dry_run, count: 1, paths: [{ bucket: "photos", path: "a_conflicted_copy.txt" }] });
      },
    });
    const user = userEvent.setup();
    renderAt("/maintenance");
    const card = section(await screen.findByText("Conflict copies").then((el) => el.textContent!));
    await user.clear(card.getByLabelText("Older than (days)"));
    await user.type(card.getByLabelText("Older than (days)"), "10");
    await card.findByRole("option", { name: "photos" });
    await user.selectOptions(card.getByLabelText("Bucket"), "photos");
    await user.click(card.getByRole("button", { name: "Preview" }));

    expect(await card.findByText("photos/a_conflicted_copy.txt")).toBeInTheDocument();
    expect(await body(sent(CONFLICTS)[0])).toEqual({ older_than_days: 10, bucket: "photos", dry_run: true });

    await user.click(card.getByRole("button", { name: "Delete 1 file" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete 1 file?" });
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("1 file deleted.")).toBeInTheDocument();
    expect(await body(sent(CONFLICTS)[1])).toEqual({ older_than_days: 10, bucket: "photos", dry_run: false });
  });

  it("discards the preview when a criterion changes", async () => {
    serve({
      [CONFLICTS]: () => json({ dry_run: true, count: 2, paths: [] }),
    });
    const user = userEvent.setup();
    renderAt("/maintenance");
    const card = section(await screen.findByText("Conflict copies").then((el) => el.textContent!));
    await user.click(card.getByRole("button", { name: "Preview" }));
    expect(await card.findByRole("button", { name: "Delete 2 files" })).toBeInTheDocument();
    await user.type(card.getByLabelText("Older than (days)"), "0");
    expect(card.queryByRole("button", { name: "Delete 2 files" })).not.toBeInTheDocument();
  });
});

describe("a preview still under way", () => {
  it.each([
    ["Conflict copies", CONFLICTS, { dry_run: true, count: 2, paths: [] }],
    ["Overwrite backups", BACKUPS, { dry_run: true, count: 2, paths: [] }],
    ["Preserved versions", HISTORY, { dry_run: true, removed: 2, freed_bytes: 1, storage_bytes: 2 }],
  ])("is dropped when a criterion of %s changes", async (title, route, result) => {
    let answer: (response: Response) => void = () => undefined;
    serve({ [route]: () => new Promise<Response>((resolve) => (answer = resolve)) });
    const user = userEvent.setup();
    renderAt("/maintenance");
    const card = section(await screen.findByRole("heading", { name: title }).then((el) => el.textContent!));
    await user.click(card.getByRole("button", { name: "Preview" }));
    await waitFor(() => expect(sent(route)).toHaveLength(1));
    await user.type(card.getByLabelText("Older than (days)"), "0");
    answer(json(result));
    await waitFor(() => expect(card.getByRole("button", { name: "Preview" })).toBeEnabled());
    expect(card.queryByRole("button", { name: /2/ })).not.toBeInTheDocument();
  });
});

describe("preserved versions", () => {
  it("leaves empty bounds to the policy and sends the size budget in bytes", async () => {
    serve({
      [HISTORY]: () => json({ dry_run: true, removed: 0, freed_bytes: 0, storage_bytes: 2048 }),
    });
    const user = userEvent.setup();
    renderAt("/maintenance");
    const card = section(await screen.findByText("Preserved versions").then((el) => el.textContent!));
    await user.type(card.getByLabelText("Size budget (MB)"), "3");
    await user.click(card.getByRole("button", { name: "Preview" }));
    expect(await card.findByText("Nothing to remove; 2 kB in use.")).toBeInTheDocument();
    expect(await body(sent(HISTORY)[0])).toEqual({
      older_than_days: null,
      max_bytes: 3 * 1024 * 1024,
      bucket: null,
      dry_run: true,
    });
  });
});

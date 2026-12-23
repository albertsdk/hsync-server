// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { I18nProvider } from "../i18n";
import { RichText, TokenReveal } from "./common";
import { ToastProvider, useToast } from "./ui/toast";

function renderWithProviders(ui: React.ReactNode) {
  return render(
    <I18nProvider>
      <ToastProvider>{ui}</ToastProvider>
    </I18nProvider>,
  );
}

describe("TokenReveal", () => {
  it("closes only through its explicit action", () => {
    const onClose = vi.fn();
    renderWithProviders(<TokenReveal open title="Account created" token="hs_x_secret" onClose={onClose} />);
    const dialog = screen.getByRole("dialog", { name: "Account created" });

    fireEvent(dialog, new Event("cancel", { cancelable: true }));
    expect(onClose).not.toHaveBeenCalled();
    expect(within(dialog).queryByRole("button", { name: "Close" })).not.toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("button", { name: "I have saved it" }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("reports a refused copy inside the dialog, where it can be read", async () => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: () => Promise.reject(new Error("denied")) },
    });
    try {
      renderWithProviders(<TokenReveal open title="Account created" token="hs_x_secret" onClose={() => undefined} />);
      const dialog = screen.getByRole("dialog", { name: "Account created" });
      fireEvent.click(within(dialog).getByRole("button", { name: "Copy" }));
      expect(await within(dialog).findByRole("alert")).toHaveTextContent("The browser refused the copy");
    } finally {
      Reflect.deleteProperty(navigator, "clipboard");
    }
  });
});

describe("toasts", () => {
  function Notify() {
    const toast = useToast();
    return (
      <button type="button" onClick={() => toast.error("Name taken")}>
        notify
      </button>
    );
  }

  it("render in the page when no modal is open", () => {
    renderWithProviders(<Notify />);
    fireEvent.click(screen.getByRole("button", { name: "notify" }));
    const alert = screen.getByRole("alert");
    expect(alert.closest("dialog")).toBeNull();
  });
});

describe("RichText", () => {
  it("renders backticked commands as code", () => {
    const { container } = render(<RichText text="Run `hsync-server admin tls rotate` now." />);
    expect(container.querySelector("code")).toHaveTextContent("hsync-server admin tls rotate");
    expect(container).toHaveTextContent("Run hsync-server admin tls rotate now.");
  });
});

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { storageSentence } from "../state/storageHealth";
import { expectNoA11yViolations } from "../test/a11y";
import { SaveIndicator, type SaveIndicatorProps } from "./SaveIndicator";

const SAVED_AT = Date.UTC(2026, 2, 9, 12);
const savedDate = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
}).format(new Date(SAVED_AT));

const NAMED: [string, SaveIndicatorProps, string][] = [
  ["saved", { state: "saved" }, "Saved"],
  ["saving", { state: "saving" }, "Saving"],
  ["offline", { state: "offline" }, "Not saved yet"],
  [
    "offline with a count",
    { state: "offline", waiting: 2 },
    "Not saved yet, 2 waiting to send",
  ],
  [
    "guest waiting",
    { state: "waiting", waiting: 3 },
    "Not saved yet, 3 waiting to send",
  ],
  [
    "away on the device",
    { state: "away", cause: "device", waiting: 2 },
    "You're offline, 2 waiting to send",
  ],
  [
    "away from the host",
    { state: "away", cause: "host", waiting: 2 },
    "Can't reach the host, 2 waiting to send",
  ],
  [
    "away with nothing waiting",
    { state: "away", cause: "host" },
    "Can't reach the host",
  ],
  [
    "unreachable",
    { state: "unreachable", savedAt: SAVED_AT },
    `Saved copy from ${savedDate}`,
  ],
  [
    "unkept",
    { state: "unkept", storageCause: "blocked" },
    "Not kept on this device",
  ],
  [
    "failed unreadable",
    { state: "failed", failure: "unreadable" },
    "Save failed",
  ],
  ["failed unknown", { state: "failed", failure: "unknown" }, "Save failed"],
  [
    "failed project unavailable",
    { state: "failed", failure: "project-unavailable", reason: "Missing." },
    "Project can't be saved",
  ],
];

describe("SaveIndicator light", () => {
  it.each(NAMED)(
    "is one button named for %s, with the name as its title",
    (_label, props, name) => {
      render(<SaveIndicator {...props} />);
      const button = screen.getByRole("button", { name });
      expect(screen.getAllByRole("button")).toHaveLength(1);
      expect(button).toHaveAttribute("title", name);
      expect(button).toHaveAttribute("aria-haspopup", "dialog");
      expect(button).toHaveAttribute("aria-expanded", "false");
      expect(button.closest(".sys-save")).not.toBeNull();
    },
  );

  it.each(NAMED)(
    "keeps exactly one status and no alert for %s",
    (_label, props) => {
      render(<SaveIndicator {...props} />);
      expect(screen.getAllByRole("status")).toHaveLength(1);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.queryByRole("group")).not.toBeInTheDocument();
      expect(screen.getByRole("status").closest("button")).toBeNull();
      expect(screen.getByRole("status")).toHaveClass("sr-only");
    },
  );

  it("keeps an empty status mounted when the device does not keep the saved copy, and fills the same node when a save fails", () => {
    const { rerender } = render(
      <SaveIndicator state="unkept" storageCause="full" />,
    );
    const status = screen.getByRole("status");
    expect(screen.getAllByRole("status")).toHaveLength(1);
    expect(status).toHaveTextContent("");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    rerender(<SaveIndicator state="failed" failure="unreadable" />);
    expect(screen.getByRole("status")).toBe(status);
    expect(status).toHaveTextContent("Save failed");
  });

  it("speaks the away sentence in the one status", () => {
    render(<SaveIndicator state="away" cause="host" waiting={2} />);
    expect(screen.getByRole("status")).toHaveTextContent(
      /^Can't reach the host, 2 waiting to send\. This page keeps trying\.$/,
    );
  });

  it("flips aria-expanded as the popover opens and closes", () => {
    render(<SaveIndicator state="saving" />);
    const button = screen.getByRole("button", { name: "Saving" });
    fireEvent.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(button).toHaveAttribute("aria-controls");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(
      document.getElementById(button.getAttribute("aria-controls") ?? ""),
    ).not.toBeNull();
    fireEvent.keyDown(document.activeElement ?? document.body, {
      key: "Escape",
    });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("keeps the one status mounted while the popover is open", () => {
    render(<SaveIndicator state="failed" failure="unreadable" />);
    fireEvent.click(screen.getByRole("button", { name: "Save failed" }));
    expect(screen.getAllByRole("status")).toHaveLength(1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("has no Retry or Download beside the light, even when given actions", () => {
    render(
      <SaveIndicator
        state="failed"
        failure="unreadable"
        action={{ kind: "retry", run: () => undefined }}
        onDownload={() => undefined}
      />,
    );
    expect(screen.getAllByRole("button")).toHaveLength(1);
    expect(
      screen.queryByRole("button", { name: /Retry|Download/ }),
    ).not.toBeInTheDocument();
  });

  it("draws a 12 px check for an editor when saved, and a stronger one just after a save", () => {
    const { container, rerender } = render(<SaveIndicator state="saved" />);
    const check = container.querySelector(".sys-save-btn svg");
    expect(check).not.toBeNull();
    expect(check).toHaveAttribute("width", "12");
    rerender(<SaveIndicator state="saved" justSaved />);
    expect(container.querySelector(".sys-save-btn svg")).toHaveAttribute(
      "width",
      "12",
    );
  });

  it("draws warning states at 16 px", () => {
    const { container } = render(
      <SaveIndicator state="failed" failure="unreadable" />,
    );
    expect(container.querySelector(".sys-save-btn svg")).toHaveAttribute(
      "width",
      "16",
    );
  });

  it("keeps the compact form's glyph and count", () => {
    const { container } = render(
      <SaveIndicator state="away" cause="host" waiting={3} compact />,
    );
    expect(container.querySelector(".sys-save")).toHaveClass(
      "sys-save--compact",
    );
    expect(container.querySelector(".sys-save-count")).toHaveTextContent("3");
  });

  it("says the waiting count in the words beside the glyph", () => {
    render(<SaveIndicator state="away" cause="host" waiting={2} />);
    expect(screen.getByRole("button")).toHaveTextContent(
      "Can't reach the host · 2 waiting to send",
    );
  });

  it("carries the storage sentence for an unkept light into its popover", () => {
    render(<SaveIndicator state="unkept" storageCause="blocked" />);
    fireEvent.click(
      screen.getByRole("button", { name: "Not kept on this device" }),
    );
    expect(screen.getByRole("dialog")).toHaveTextContent(
      storageSentence("blocked"),
    );
  });

  it.each(NAMED)("has no axe violations for %s", async (_label, props) => {
    const { container } = render(<SaveIndicator {...props} />);
    await expectNoA11yViolations(container);
  });
});

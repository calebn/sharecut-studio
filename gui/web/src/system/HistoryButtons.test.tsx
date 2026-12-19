import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { HistoryButtons } from "./HistoryButtons";

describe("HistoryButtons", () => {
  it("names the step Undo would take back in its tooltip, not in its name", () => {
    render(<HistoryButtons undoStep="Muted track Host" />);
    const undo = screen.getByRole("button", { name: "Undo" });
    expect(undo.getAttribute("title")).toMatch(/^Undo Muted track Host/);
  });

  it("keeps the plain tooltip when it has no step and the reason when Undo is off", () => {
    const { rerender } = render(<HistoryButtons />);
    expect(screen.getByRole("button", { name: "Undo" }).title).toMatch(/^Undo/);
    rerender(
      <HistoryButtons
        canUndo={false}
        undoReason="Nothing to undo."
        undoStep="X"
      />,
    );
    expect(screen.getByRole("button", { name: "Undo" })).toHaveAttribute(
      "title",
      "Nothing to undo.",
    );
  });

  it("keeps an unavailable Undo and Redo focusable, described by their reason, and inert", async () => {
    const user = userEvent.setup();
    const onUndo = vi.fn();
    const onRedo = vi.fn();
    render(
      <HistoryButtons
        canUndo={false}
        canRedo={false}
        undoReason="Nothing to undo."
        redoReason="Nothing to redo."
        onUndo={onUndo}
        onRedo={onRedo}
      />,
    );
    const undo = screen.getByRole("button", { name: "Undo" });
    const redo = screen.getByRole("button", { name: "Redo" });
    expect(undo).toHaveAttribute("aria-disabled", "true");
    expect(undo).toHaveAccessibleDescription("Nothing to undo.");
    expect(redo).toHaveAccessibleDescription("Nothing to redo.");
    undo.focus();
    expect(undo).toHaveFocus();
    await user.click(undo);
    await user.click(redo);
    expect(onUndo).not.toHaveBeenCalled();
    expect(onRedo).not.toHaveBeenCalled();
  });

  it("runs Undo when it is available", async () => {
    const onUndo = vi.fn();
    render(<HistoryButtons onUndo={onUndo} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Undo" }));
    expect(onUndo).toHaveBeenCalledOnce();
  });
});

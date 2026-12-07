import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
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
});

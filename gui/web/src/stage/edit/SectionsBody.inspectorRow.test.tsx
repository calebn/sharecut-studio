import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { InspectorSection } from "../../system/InspectorSheet";
import { SectionsBody } from "./SectionsBody";

const selection = vi.hoisted(() => ({
  current: [] as readonly InspectorSection[],
}));

vi.mock("../../state/useDaw", () => ({
  useDaw: (selector: (state: { selection: null }) => unknown) =>
    selector({ selection: null }),
}));
vi.mock("./selectionSections", () => ({
  useSelectionSections: () => selection.current,
}));

const row = (sectionId: string) => ({
  id: "same",
  label: `${sectionId} label`,
  control: <input aria-label={`${sectionId} input`} defaultValue={sectionId} />,
});

describe("SectionsBody row identity", () => {
  it("uses section-qualified keys for duplicate row IDs across reorder and filter", () => {
    selection.current = [
      { id: "first", rows: [row("first")] },
      { id: "second", rows: [row("second")] },
      { id: "range", rows: [row("range")] },
    ];
    const { rerender } = render(<SectionsBody withRange={false} />);
    expect(screen.queryByRole("textbox", { name: "range input" })).toBeNull();
    const second = screen.getByRole("textbox", { name: "second input" });
    second.focus();
    fireEvent.change(second, { target: { value: "typed value" } });
    expect(second).toHaveValue("typed value");

    selection.current = [
      { id: "second", rows: [row("second")] },
      { id: "first", rows: [row("first")] },
      { id: "range", rows: [row("range")] },
    ];
    act(() => rerender(<SectionsBody withRange={false} />));
    expect(
      screen
        .getAllByRole("textbox")
        .map((input) => input.getAttribute("aria-label")),
    ).toEqual(["second input", "first input"]);
    expect(screen.getByRole("textbox", { name: "second input" })).toBe(second);
    expect(screen.getByRole("textbox", { name: "second input" })).toHaveFocus();
    expect(second).toHaveValue("typed value");

    act(() => rerender(<SectionsBody withRange />));
    expect(screen.getByRole("textbox", { name: "range input" })).toBeVisible();
    expect(screen.getByRole("textbox", { name: "second input" })).toBe(second);
    expect(second).toHaveFocus();
    expect(second).toHaveValue("typed value");
    expect(
      screen
        .getByRole("textbox", { name: "second input" })
        .closest(".sys-inspector-row"),
    ).not.toHaveAttribute("data-row");
  });
});

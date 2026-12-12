import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ChaptersList } from "../../stages/deliver/ChaptersList";
import { DeliverSection } from "../../stages/deliver/DeliverSection";
import { openFeedSource } from "./feedSource";

vi.mock("../../commands/pointer", () => ({ runPointerCommand: vi.fn() }));

function chapters(state: "ready" | "loading") {
  render(
    <ChaptersList
      chapters={[]}
      total={60}
      state={state}
      onRetitle={vi.fn()}
      onRetime={vi.fn()}
      onPlayFrom={vi.fn()}
      onRemove={vi.fn()}
      onAdd={vi.fn()}
    />,
  );
  screen.getByRole("region", { name: "Chapters" }).scrollIntoView = vi.fn();
}

describe("openFeedSource", () => {
  it("focuses the first control in a ready section", () => {
    chapters("ready");

    openFeedSource("chapters");

    expect(
      screen.getByRole("button", { name: "Add at playhead" }),
    ).toHaveFocus();
    expect(
      screen.getByRole("heading", { name: "Chapters" }),
    ).not.toHaveAttribute("tabindex");
  });

  it("focuses the section heading when the first control cannot receive focus", () => {
    render(
      <DeliverSection title="Clips">
        <button type="button" disabled>
          Find
        </button>
      </DeliverSection>,
    );
    screen.getByRole("region", { name: "Clips" }).scrollIntoView = vi.fn();
    const heading = screen.getByRole("heading", { name: "Clips" });

    openFeedSource("clips");

    expect(heading).toHaveFocus();
    expect(heading).toHaveAttribute("tabindex", "-1");
  });

  it("focuses the section heading while its controls are loading", () => {
    chapters("loading");
    const heading = screen.getByRole("heading", { name: "Chapters" });

    openFeedSource("chapters");

    expect(heading).toHaveFocus();
    expect(heading).toHaveAttribute("tabindex", "-1");
  });
});

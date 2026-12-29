import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { expectNoA11yViolations } from "../../test/a11y";
import { CLEAR_FACTS, OPEN_FACTS } from "./deliverFixture";
import { type ReadinessRow, readinessRows } from "./deliverLogic";
import { Readiness } from "./Readiness";
import * as stories from "./Readiness.stories";

function Rail({
  rows,
  initial = null,
  onToggle,
}: {
  rows: readonly ReadinessRow[];
  initial?: boolean | null;
  onToggle?: (open: boolean) => void;
}) {
  const [open, setOpen] = useState<boolean | null>(initial);
  return (
    <Readiness
      variant="rail"
      rows={rows}
      onFix={() => {}}
      open={open}
      onToggle={(next) => {
        setOpen(next);
        onToggle?.(next);
      }}
    />
  );
}

const toggle = () =>
  within(screen.getByRole("heading", { level: 2 })).getByRole("button");

describe("Readiness as the rail header", () => {
  it("holds the toggle in its h2 and drops the live region", async () => {
    const { container } = render(<Rail rows={readinessRows(OPEN_FACTS)} />);
    const heading = screen.getByRole("heading", { level: 2 });
    const button = within(heading).getByRole("button", {
      name: "2 things left. You can still export.",
    });
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(container.querySelector("[aria-live]")).toBeNull();
    expect(
      screen.getByRole("region", {
        name: "2 things left. You can still export.",
      }),
    ).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it("opens by itself while a row needs you, and stays closed when all is clear", () => {
    const { unmount } = render(<Rail rows={readinessRows(OPEN_FACTS)} />);
    expect(screen.getByRole("list")).toBeInTheDocument();
    unmount();
    render(<Rail rows={readinessRows(CLEAR_FACTS)} />);
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("lets the person's toggle win over the rows", async () => {
    const onToggle = vi.fn();
    const { rerender } = render(
      <Rail rows={readinessRows(OPEN_FACTS)} onToggle={onToggle} />,
    );
    await userEvent.click(toggle());
    expect(onToggle).toHaveBeenLastCalledWith(false);
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
    rerender(<Rail rows={readinessRows(OPEN_FACTS)} onToggle={onToggle} />);
    expect(screen.queryByRole("list")).toBeNull();
    await userEvent.click(toggle());
    expect(onToggle).toHaveBeenLastCalledWith(true);
    expect(toggle()).toHaveAttribute(
      "aria-controls",
      screen.getByRole("list").id,
    );
  });

  it("opens from a stored choice even when all is clear", () => {
    render(<Rail rows={readinessRows(CLEAR_FACTS)} initial />);
    expect(toggle()).toHaveAttribute("aria-expanded", "true");
    expect(screen.getAllByRole("listitem").length).toBeGreaterThan(0);
  });

  it("keeps Fix buttons out of the tab order while closed", async () => {
    render(
      <>
        <Rail rows={readinessRows(OPEN_FACTS)} initial={false} />
        <button type="button">Next stop</button>
      </>,
    );
    expect(
      screen.queryByRole("button", { name: "Fix unsure words" }),
    ).toBeNull();
    toggle().focus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Next stop" })).toHaveFocus();
  });

  it("goes from the toggle to the Fix buttons while open", async () => {
    render(<Rail rows={readinessRows(OPEN_FACTS)} />);
    toggle().focus();
    await userEvent.tab();
    expect(
      screen.getByRole("button", { name: "Resolve comments" }),
    ).toHaveFocus();
  });

  it("returns focus to the rail toggle when the focused fix is resolved", () => {
    const { rerender } = render(<Rail rows={readinessRows(OPEN_FACTS)} />);
    const fix = screen.getByRole("button", { name: "Resolve comments" });
    fix.focus();
    expect(fix).toHaveFocus();

    rerender(<Rail rows={readinessRows(CLEAR_FACTS)} />);

    expect(
      screen.queryByRole("button", { name: "Resolve comments" }),
    ).toBeNull();
    expect(toggle()).toHaveFocus();
  });

  it("does not take focus from an unrelated control during resolution", () => {
    const { rerender } = render(
      <>
        <Rail rows={readinessRows(OPEN_FACTS)} />
        <button type="button">Outside</button>
      </>,
    );
    screen.getByRole("button", { name: "Resolve comments" }).focus();
    const outside = screen.getByRole("button", { name: "Outside" });
    outside.focus();
    expect(outside).toHaveFocus();

    rerender(
      <>
        <Rail rows={readinessRows(CLEAR_FACTS)} />
        <button type="button">Outside</button>
      </>,
    );

    expect(screen.getByRole("button", { name: "Outside" })).toHaveFocus();
  });
});

describe("Readiness as a section", () => {
  it("keeps its polite heading and every row", () => {
    const { container } = render(
      <Readiness rows={readinessRows(CLEAR_FACTS)} onFix={() => {}} />,
    );
    const heading = screen.getByRole("heading", { name: "Ready to export" });
    expect(heading).toHaveAttribute("aria-live", "polite");
    expect(within(heading).queryByRole("button")).toBeNull();
    expect(container.querySelector("[data-variant]")).toBeNull();
    expect(screen.getAllByRole("listitem")).toHaveLength(
      readinessRows(CLEAR_FACTS).length,
    );
  });
});

setProjectAnnotations(preview);

const { AllClear, ItemsOpen, AfterExport, RailItemsOpen, RailAllClear } =
  composeStories({
    ...stories,
    RailItemsOpen: { ...stories.RailItemsOpen, play: undefined },
  });

async function runStory(story: object) {
  const Story = story as ComponentType & {
    args: object;
    play?: (context: object) => unknown;
  };
  for (const arg of Object.values(Story.args))
    (arg as { mockClear?: () => void } | undefined)?.mockClear?.();
  const { container } = render(<Story />);
  await Story.play?.({ canvasElement: container, args: Story.args });
  return container;
}

describe("Readiness stories", () => {
  it("says ready with nothing to press", async () => {
    const canvasElement = await runStory(AllClear);
    expect(
      within(canvasElement).getByText("Ready to export"),
    ).toBeInTheDocument();
    expect(within(canvasElement).queryByRole("button")).toBeNull();
  });

  it("sends Fix to the stage that owns the item", async () => {
    const canvasElement = await runStory(ItemsOpen);
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: "Fix unsure words" }),
    );
    expect(ItemsOpen.args.onFix).toHaveBeenCalledWith("review", "unsure-words");
  });

  it("shows the measured loudness", async () => {
    const canvasElement = await runStory(AfterExport);
    expect(within(canvasElement).getByText("−16.1 LUFS")).toBeInTheDocument();
  });

  it("opens the rail header with items and closes it", async () => {
    const canvasElement = await runStory(RailItemsOpen);
    const view = within(canvasElement);
    const toggle = within(view.getByRole("heading", { level: 2 })).getByRole(
      "button",
    );
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(
      view.getByRole("button", { name: "Resolve comments" }),
    ).toBeVisible();
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(view.queryByRole("button", { name: "Resolve comments" })).toBeNull();
  });

  it("keeps the rail header closed when all clear", async () => {
    const canvasElement = await runStory(RailAllClear);
    const view = within(canvasElement);
    expect(
      view.getByRole("button", { name: "Ready to export" }),
    ).toHaveAttribute("aria-expanded", "false");
    expect(view.queryByRole("list")).toBeNull();
  });
});

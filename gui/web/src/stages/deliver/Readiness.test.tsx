import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../../test/a11y";
import { CLEAR_FACTS, OPEN_FACTS } from "./deliverFixture";
import { type ReadinessRow, readinessRows } from "./deliverLogic";
import { Readiness } from "./Readiness";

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

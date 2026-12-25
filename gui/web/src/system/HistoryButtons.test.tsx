import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FeedbackToast } from "../feedback/FeedbackToast";
import { useDawStore } from "../state/dawStore";
import { expectTip } from "../test/expectTip";
import { HistoryButtons } from "./HistoryButtons";

describe("HistoryButtons", () => {
  it("names the step Undo would take back in its tooltip, not in its name", () => {
    render(<HistoryButtons undoStep="Muted track Host" />);
    const undo = screen.getByRole("button", { name: "Undo" });
    expect(undo.getAttribute("data-tip")).toMatch(/^Undo Muted track Host/);
  });

  it("keeps the plain tooltip when it has no step and the reason when Undo is off", () => {
    const { rerender } = render(<HistoryButtons />);
    expect(
      screen.getByRole("button", { name: "Undo" }).getAttribute("data-tip"),
    ).toMatch(/^Undo/);
    rerender(
      <HistoryButtons
        canUndo={false}
        undoReason="Nothing to undo."
        undoStep="X"
      />,
    );
    expectTip(screen.getByRole("button", { name: "Undo" }), "Nothing to undo.");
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

  it("wraps Redo and its unavailable note in .sys-header-redo as :last-child when narrowRedo is enabled", () => {
    const { container } = render(
      <HistoryButtons
        narrowRedo
        canUndo
        canRedo={false}
        redoReason="Nothing to redo."
      />,
    );
    const redoSlot = container.querySelector(
      ".sys-header-history > :last-child",
    );
    expect(redoSlot).toHaveClass("sys-header-redo");
    expect(
      within(redoSlot as HTMLElement).getByRole("button", { name: "Redo" }),
    ).toHaveAttribute("aria-disabled", "true");
    expect(redoSlot).toHaveTextContent("Nothing to redo.");
  });

  it("runs Undo when it is available", async () => {
    const onUndo = vi.fn();
    render(<HistoryButtons onUndo={onUndo} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Undo" }));
    expect(onUndo).toHaveBeenCalledOnce();
  });

  describe("pressing an unavailable control", () => {
    beforeEach(() => {
      vi.stubGlobal(
        "IntersectionObserver",
        class {
          constructor(
            callback: (entries: Partial<IntersectionObserverEntry>[]) => void,
          ) {
            callback([{ isIntersecting: true, intersectionRatio: 1 }]);
          }
          observe() {}
          disconnect() {}
        },
      );
      useDawStore.setState({ feedbackToast: null, statusAnnouncement: "" });
    });

    afterEach(() => vi.unstubAllGlobals());

    const unavailable = (
      <>
        <HistoryButtons
          canUndo={false}
          canRedo={false}
          undoReason="Nothing to undo."
          redoReason="Nothing to redo."
        />
        <FeedbackToast />
      </>
    );

    it("shows the reason as a toast and announces it, without taking focus", async () => {
      const user = userEvent.setup();
      render(unavailable);
      const undo = screen.getByRole("button", { name: "Undo" });
      await user.hover(undo);
      undo.focus();
      expect(useDawStore.getState().feedbackToast).toBeNull();
      await user.keyboard("{Enter}");
      const region = screen.getByLabelText("Status messages");
      expect(await within(region).findByText("Nothing to undo.")).toBeVisible();
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Nothing to undo.",
      );
      expect(undo).toHaveFocus();
      await user.click(screen.getByRole("button", { name: "Redo" }));
      expect(await within(region).findByText("Nothing to redo.")).toBeVisible();
    });

    it("does not stack a repeated press", async () => {
      const user = userEvent.setup();
      render(unavailable);
      const undo = screen.getByRole("button", { name: "Undo" });
      await user.click(undo);
      const { statusAnnouncementSeq, feedbackToast } = useDawStore.getState();
      await user.click(undo);
      await user.click(undo);
      expect(useDawStore.getState().statusAnnouncementSeq).toBe(
        statusAnnouncementSeq,
      );
      expect(useDawStore.getState().feedbackToast?.id).toBe(feedbackToast?.id);
      expect(
        within(screen.getByLabelText("Status messages")).getAllByText(
          "Nothing to undo.",
        ),
      ).toHaveLength(1);
    });

    it("says nothing while history is loading", async () => {
      render(
        <>
          <HistoryButtons loading undoReason="Nothing to undo." />
          <FeedbackToast />
        </>,
      );
      await userEvent
        .setup()
        .click(screen.getByRole("button", { name: "Undo" }));
      expect(useDawStore.getState().feedbackToast).toBeNull();
    });
  });
});

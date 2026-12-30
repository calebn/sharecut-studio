import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { ContextStrip } from "./ContextStrip";
import type { ReviewItem } from "./reviewQueueModel";

const item = (id: string, at: number): ReviewItem => ({
  id,
  kind: "suggestion",
  at,
  savedSeconds: 1,
});

describe("ContextStrip", () => {
  it("leaves the queue's marks alone while the playhead moves", () => {
    let reads = 0;
    const marked = {
      ...item("a", 30),
      get at() {
        reads += 1;
        return 30;
      },
    };
    const { container } = render(
      <ContextStrip items={[marked]} duration={60} selectedId={null} />,
    );
    reads = 0;
    act(() => useDawStore.setState({ playheadSec: 15 }));
    expect(
      container.querySelector<HTMLElement>(".sys-overview-playhead")?.style
        .insetInlineStart,
    ).toBe("25%");
    expect(reads).toBe(0);
  });

  it("moves the current mark with the selection and adds a new item's", () => {
    const items = [item("a", 10), item("b", 30)];
    const strip = (shown: ReviewItem[], selectedId: string) => (
      <ContextStrip items={shown} duration={60} selectedId={selectedId} />
    );
    const { container, rerender } = render(strip(items, "a"));
    const current = () =>
      [...container.querySelectorAll(".sys-overview-tick")].map((mark) =>
        mark.classList.contains("is-current"),
      );
    expect(current()).toEqual([true, false]);
    rerender(strip(items, "b"));
    expect(current()).toEqual([false, true]);
    rerender(strip([...items, item("c", 50)], "b"));
    expect(current()).toEqual([false, true, false]);
  });

  it("draws no tick for an unplaced item and does not throw", () => {
    const { container } = render(
      <ContextStrip
        items={[item("a", 30), item("u", Number.POSITIVE_INFINITY)]}
        duration={60}
        selectedId="u"
      />,
    );
    expect(container.querySelectorAll(".sys-overview-tick")).toHaveLength(1);
  });

  it("keeps SVG tick references identical across 60 playback frames while updating ARIA and playhead position", async () => {
    let reads = 0;
    const watchedItems: ReviewItem[] = [
      {
        ...item("s1", 12),
        get at() {
          reads += 1;
          return 12;
        },
      },
      {
        id: "m1",
        kind: "comment",
        get at() {
          reads += 1;
          return 42;
        },
        savedSeconds: 0,
      },
    ];
    useDawStore.setState({ playheadSec: 0 });
    const { container } = render(
      <ContextStrip items={watchedItems} duration={60} selectedId="s1" />,
    );
    const initialLine = container.querySelector("line.sys-overview-tick");
    const initialDot = container.querySelector(".sys-overview-dot");
    expect(initialLine).not.toBeNull();
    expect(initialDot).not.toBeNull();
    reads = 0;

    for (let f = 1; f <= 60; f += 1) {
      act(() => useDawStore.setState({ playheadSec: f * 0.5 }));
    }

    expect(reads).toBe(0);
    expect(container.querySelector("line.sys-overview-tick")).toBe(initialLine);
    expect(container.querySelector(".sys-overview-dot")).toBe(initialDot);

    const slider = screen.getByRole("slider", {
      name: "Episode overview, queue markers",
    });
    expect(slider).toHaveAttribute("aria-valuenow", "30");
    expect(slider).toHaveAttribute("aria-valuetext", "0:30 of 1:00");
    expect(
      container.querySelector<HTMLElement>(".sys-overview-playhead")?.style
        .insetInlineStart,
    ).toBe("50%");

    await expectNoA11yViolations(container);
  });

  describe("seeking", () => {
    beforeEach(() => {
      clearRegisteredCommands();
      registerDawCommands();
      useDawStore.setState({
        playheadSec: 0,
        guestMode: "comment",
        project: minimalProject({ timeline_duration_sec: 60 }),
      });
    });

    it("seeks the transport to the clicked spot, even for a guest", async () => {
      render(<ContextStrip items={[]} duration={60} selectedId={null} />);
      const strip = screen.getByRole("slider", {
        name: "Episode overview, queue markers",
      });
      vi.spyOn(strip, "getBoundingClientRect").mockReturnValue({
        left: 0,
        width: 200,
        right: 200,
        top: 0,
        bottom: 32,
        height: 32,
        x: 0,
        y: 0,
        toJSON: () => ({}),
      });
      fireEvent.click(strip, { clientX: 50, detail: 1 });
      await waitFor(() => expect(useDawStore.getState().playheadSec).toBe(15));
    });

    it("puts a comment clip's playhead and auto-stop bound back when a drag is cancelled", async () => {
      render(<ContextStrip items={[]} duration={60} selectedId={null} />);
      const strip = screen.getByRole("slider", {
        name: "Episode overview, queue markers",
      });
      vi.spyOn(strip, "getBoundingClientRect").mockReturnValue({
        left: 0,
        width: 200,
        right: 200,
        top: 0,
        bottom: 32,
        height: 32,
        x: 0,
        y: 0,
        toJSON: () => ({}),
      });
      act(() =>
        useDawStore.getState().beginAudition({ playheadSec: 10, untilSec: 14 }),
      );
      fireEvent.pointerDown(strip, { pointerId: 1, clientX: 40 });
      fireEvent.pointerMove(strip, { pointerId: 1, clientX: 120 });
      await waitFor(() => expect(useDawStore.getState().playheadSec).toBe(36));
      expect(useDawStore.getState().playUntilSec).toBeNull();
      fireEvent.keyDown(document.body, { key: "Escape" });
      await waitFor(() => expect(useDawStore.getState().playheadSec).toBe(10));
      expect(useDawStore.getState().playUntilSec).toBe(14);
    });
  });
});

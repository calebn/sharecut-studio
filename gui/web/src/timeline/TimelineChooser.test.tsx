import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { at, first as firstItem } from "../test/at";
import { minimalProject, sampleTrack } from "../test/fixtures";
import * as chooserTargets from "./chooserTargets";
import type { HitCandidate } from "./hitCandidates";
import type { ChooserView, HitRouter } from "./hitRouting";
import { hitTargetProps, type ResolvedHit } from "./hitTargets";
import { TimelineChooser } from "./TimelineChooser";

const fixtures: Element[] = [];
const bounds = { left: 0, top: 0, right: 360, bottom: 800 };

function target(attrs: Record<string, string>): Element {
  const el = document.createElement("button");
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  document.body.append(el);
  fixtures.push(el);
  return el;
}

function hit(
  element: Element,
  c: Pick<HitCandidate, "kind" | "x"> & Partial<HitCandidate>,
): ResolvedHit {
  return {
    element,
    candidate: {
      id: "c",
      y: 112,
      distance: 1,
      priority: 4,
      selected: false,
      ...c,
    },
  };
}

let router: HitRouter;
let announce: ReturnType<typeof vi.fn<(message: string) => void>>;
let view: ChooserView;

beforeEach(() => {
  router = {
    dispose: vi.fn(),
    defers: vi.fn(() => false),
    claimsClick: vi.fn(() => false),
    longPress: vi.fn(),
    cancelPress: vi.fn(),
    choose: vi.fn(),
    openCreate: vi.fn(),
    close: vi.fn(),
    disarm: vi.fn(),
  };
  announce = vi.fn<(message: string) => void>();
  useDawStore.setState({
    announceStatus: announce,
    project: minimalProject({ tracks: [sampleTrack({ id: "host" })] }),
  });
  view = {
    origin: { x: 180, y: 400 },
    fingerDown: true,
    over: null,
    armed: false,
    hits: [
      hit(target(hitTargetProps("trim-in", "clip-b", 2)), {
        kind: "trim-in",
        x: 204,
      }),
      hit(
        target(
          hitTargetProps("envelope-point", "pt", 2, {
            selected: true,
            detail: "0.80",
          }),
        ),
        { kind: "envelope-point", x: 200, priority: 9, selected: true },
      ),
    ],
  };
});

afterEach(() => {
  cleanup();
  for (const el of fixtures.splice(0)) el.remove();
});

function tree(overrides: Partial<ChooserView> = {}) {
  return (
    <TimelineChooser
      view={{ ...view, ...overrides }}
      router={router}
      bounds={bounds}
    />
  );
}

function show(overrides: Partial<ChooserView> = {}) {
  return render(tree(overrides));
}

const chips = () => screen.getAllByRole("menuitem");
const caption = () =>
  document.querySelector(".edit-target-chooser-caption")?.textContent;

function chipFor(name: RegExp) {
  return screen.getByRole("menuitem", { name });
}

describe("TimelineChooser", () => {
  it("attaches its target fan only after the layer enters the top layer", () => {
    const atShow: (Element | null)[] = [];
    const entered = vi
      .spyOn(HTMLElement.prototype, "showPopover")
      .mockImplementation(function (this: HTMLElement) {
        atShow.push(document.querySelector('[role="menu"]'));
        this.removeAttribute("popover");
      });
    try {
      show();
      expect(atShow).toEqual([null]);
      expect(screen.getByRole("menu")).toBeVisible();
    } finally {
      entered.mockRestore();
    }
  });

  it("enters the top layer as a popover and leaves it on close", () => {
    const showPopover = vi.spyOn(HTMLElement.prototype, "showPopover");
    const hidePopover = vi.spyOn(HTMLElement.prototype, "hidePopover");
    const { unmount } = show();
    const layer = document.body.querySelector(".timeline-chooser-layer");
    expect(layer).not.toBeNull();
    expect(showPopover.mock.contexts).toContain(layer);
    unmount();
    expect(hidePopover.mock.contexts).toContain(layer);
    showPopover.mockRestore();
    hidePopover.mockRestore();
  });

  it("names each target by kind, name and time, in real-x order, and announces the count", () => {
    show();
    const menu = screen.getByRole("menu", { name: "Targets here, 2" });
    expect(menu).toContainElement(firstItem(chips()));
    expect(chips().map((c) => c.getAttribute("aria-label"))).toEqual([
      "Envelope point, 0.80× at 00:02.000, selected",
      "Trim start at 00:02.000",
    ]);
    expect(announce).toHaveBeenCalledWith("2 targets here", { toast: false });
    expect(chips().map((c) => c.getAttribute("aria-checked"))).toEqual([
      null,
      null,
    ]);
  });

  it("tells stacked comment pins apart by author", () => {
    const pins = ["Ada", "Ben"].map((author, i) =>
      hit(target(hitTargetProps("comment", `c${i}`, 5, { detail: author })), {
        kind: "comment",
        id: `c${i}`,
        x: 200 + i,
      }),
    );
    show({ hits: pins });
    expect(chips().map((c) => c.getAttribute("aria-label"))).toEqual([
      "Comment, Ada at 00:05.000",
      "Comment, Ben at 00:05.000",
    ]);
  });

  it("captions the chip under the finger, and the focused chip when none is", async () => {
    const { rerender } = show();
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    expect(caption()).toBe("0.80× at 00:02.000, selected");
    rerender(tree({ over: 0 }));
    expect(caption()).toBe("Trim start at 00:02.000");
    rerender(tree({ over: null }));
    expect(caption()).toBe("0.80× at 00:02.000, selected");
    fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(caption()).toBe("Trim start at 00:02.000");
  });

  it("draws no leader, arming ring, chevron or hint", () => {
    show({ over: 0, armed: true });
    expect(
      document.querySelector(".timeline-chooser-layer svg line"),
    ).toBeNull();
    expect(
      document.querySelector(
        ".is-arming, .target-chip-axis, .target-chooser-hint",
      ),
    ).toBeNull();
  });

  describe("after a lift that picks nothing", () => {
    const HINT = "Tap an item, or tap away";
    const spoken = () =>
      announce.mock.calls.filter(([message]) => message === HINT);
    const ringed = () => document.querySelectorAll(".is-over").length;

    it("captions the hint, rings no chip and speaks it once", async () => {
      const { rerender } = show();
      await waitFor(() => expect(chips()[0]).toHaveFocus());
      rerender(tree({ fingerDown: false }));
      expect(caption()).toBe(HINT);
      expect(document.querySelector("[data-hint]")).not.toBeNull();
      expect(ringed()).toBe(0);
      expect(spoken()).toEqual([[HINT, { toast: false }]]);
    });

    it("speaks it once per open, though it shows again after a press slides off", async () => {
      const { rerender } = show();
      await waitFor(() => expect(chips()[0]).toHaveFocus());
      for (let i = 0; i < 3; i += 1) rerender(tree({ fingerDown: false }));
      rerender(tree({ fingerDown: true, over: 0 }));
      expect(caption()).toBe("Trim start at 00:02.000");
      expect(document.querySelector("[data-hint]")).toBeNull();
      rerender(tree({ fingerDown: false }));
      expect(caption()).toBe(HINT);
      expect(spoken()).toHaveLength(1);
    });

    it("shows no hint while the finger is held, and the first chip keeps its caption", async () => {
      show();
      await waitFor(() => expect(chips()[0]).toHaveFocus());
      expect(caption()).toBe("0.80× at 00:02.000, selected");
      expect(document.querySelector("[data-hint]")).toBeNull();
      expect(announce.mock.calls.map(([message]) => message)).toEqual([
        "2 targets here",
      ]);
    });

    it("gives way to the focused chip once a key has moved focus, and stays quiet", async () => {
      const { rerender } = show();
      await waitFor(() => expect(chips()[0]).toHaveFocus());
      rerender(tree({ fingerDown: false }));
      fireEvent.keyDown(window, { key: "ArrowRight" });
      expect(caption()).toBe("Trim start at 00:02.000");
      expect(chips()[1]).toHaveClass("is-over");
      expect(document.querySelector("[data-hint]")).toBeNull();
      rerender(tree({ fingerDown: true }));
      rerender(tree({ fingerDown: false }));
      expect(caption()).toBe("Trim start at 00:02.000");
      expect(announce).toHaveBeenCalledTimes(2);
    });

    it("keeps the hint gone once focus has moved, even when keys return to the first chip", async () => {
      const { rerender } = show();
      await waitFor(() => expect(chips()[0]).toHaveFocus());
      rerender(tree({ fingerDown: false }));
      fireEvent.keyDown(window, { key: "ArrowRight" });
      fireEvent.keyDown(window, { key: "ArrowLeft" });
      expect(chips()[0]).toHaveFocus();
      expect(caption()).toBe("0.80× at 00:02.000, selected");
      expect(chips()[0]).toHaveClass("is-over");
      expect(document.querySelector("[data-hint]")).toBeNull();
      fireEvent.keyDown(window, { key: "End" });
      fireEvent.keyDown(window, { key: "Home" });
      expect(document.querySelector("[data-hint]")).toBeNull();
      expect(chips()[0]).toHaveClass("is-over");
    });

    it("counts a bare focus move, as assistive technology makes it, as moved", async () => {
      const { rerender } = show();
      await waitFor(() => expect(chips()[0]).toHaveFocus());
      rerender(tree({ fingerDown: false }));
      expect(caption()).toBe(HINT);
      act(() => at(chips(), 1).focus());
      expect(caption()).toBe("Trim start at 00:02.000");
      expect(chips()[1]).toHaveClass("is-over");
      expect(document.querySelector("[data-hint]")).toBeNull();
    });

    it("speaks the hint again for a fan opened anew", async () => {
      const first = show();
      await waitFor(() => expect(chips()[0]).toHaveFocus());
      first.rerender(tree({ fingerDown: false }));
      expect(spoken()).toHaveLength(1);
      first.unmount();
      const second = show();
      await waitFor(() => expect(chips()[0]).toHaveFocus());
      second.rerender(tree({ fingerDown: false }));
      expect(spoken()).toHaveLength(2);
    });

    it("closes on Escape and has no accessibility violations", async () => {
      const { rerender } = show();
      await waitFor(() => expect(chips()[0]).toHaveFocus());
      rerender(tree({ fingerDown: false }));
      await expectNoA11yViolations(
        document.querySelector(".timeline-chooser-layer") as HTMLElement,
      );
      fireEvent.keyDown(window, { key: "Escape" });
      expect(router.close).toHaveBeenCalledOnce();
    });
  });

  it("shows the preferred first four and More, and announces the route", () => {
    const many = Array.from({ length: 7 }, (_, i) =>
      hit(target(hitTargetProps("chapter", `ch${i}`, i)), {
        kind: "chapter",
        x: i,
      }),
    );
    show({ hits: many });
    expect(chips()).toHaveLength(5);
    expect(chips().map((c) => c.getAttribute("aria-label"))).toEqual([
      ...[0, 1, 2, 3].map((i) => `Chapter, 00:0${i}.000`),
      "More targets, +3 remaining",
    ]);
    expect(
      screen.getByRole("menu", { name: "Targets here, 7, page 1 of 2" }),
    ).toBeVisible();
    expect(announce).toHaveBeenCalledWith(
      "7 targets here, use More targets for the rest",
      {
        toast: false,
      },
    );
  });

  it("never cuts the selected target, even as the second of its kind", () => {
    const kinds = [
      "trim-in",
      "roll",
      "pending-start",
      "comment",
      "chapter",
      "social-clip",
      "trim-out",
    ] as const;
    const many = kinds.map((kind, i) =>
      hit(target(hitTargetProps(kind, `k${i}`, i)), {
        kind,
        x: i * 10,
        selected: kind === "trim-out",
      }),
    );
    show({ hits: many });
    expect(chips().map((c) => c.getAttribute("aria-label"))).toEqual([
      "Trim start at 00:00.000",
      "Seam, 00:01.000",
      "Suggestion, Pending start at 00:02.000",
      "Trim end at 00:06.000, selected",
      "More targets, +3 remaining",
    ]);
  });

  it("commits a keyboard click as a virtual pick of the chip's hit index", () => {
    show();
    fireEvent.click(chipFor(/Trim start/));
    expect(router.choose).toHaveBeenCalledWith(0, "virtual");
  });

  it("commits a click that followed a pointer press with that pointer type", () => {
    show();
    const chip = chipFor(/Envelope point/);
    fireEvent.pointerDown(chip, { pointerType: "touch", button: 0 });
    fireEvent.pointerUp(chip, { pointerType: "touch" });
    fireEvent.click(chip, { detail: 1 });
    expect(router.choose).toHaveBeenCalledWith(1, "touch");
  });

  it("clears stale pointerType when a press lifts outside the fan or cancels", () => {
    show();
    const chip = chipFor(/Envelope point/);
    fireEvent.pointerDown(chip, { pointerType: "touch" });
    fireEvent.pointerUp(document.body, { pointerType: "touch" });
    fireEvent.click(chip, { detail: 1 });
    expect(router.choose).toHaveBeenLastCalledWith(1, "virtual");

    cleanup();
    vi.mocked(router.choose).mockClear();
    show();
    const nextChip = chipFor(/Envelope point/);
    fireEvent.pointerDown(nextChip, { pointerType: "touch" });
    fireEvent.pointerCancel(nextChip, { pointerType: "touch" });
    fireEvent.click(nextChip, { detail: 1 });
    expect(router.choose).toHaveBeenLastCalledWith(1, "virtual");
  });

  it("clears stale pointerType on touch drag-off under implicit pointer capture", () => {
    const spy = vi
      .spyOn(document, "elementFromPoint")
      .mockReturnValue(document.body);
    try {
      show();
      const chip = chipFor(/Envelope point/);
      fireEvent.pointerDown(chip, { pointerType: "touch", button: 0 });
      fireEvent.pointerUp(chip, {
        pointerType: "touch",
        clientX: 250,
        clientY: 250,
      });
      fireEvent.click(chip, { detail: 1 });
      expect(router.choose).toHaveBeenCalledWith(1, "virtual");
    } finally {
      spy.mockRestore();
    }
  });

  it("does not retain pointerType from More targets or secondary mouse button presses", () => {
    const many = Array.from({ length: 7 }, (_, i) =>
      hit(target(hitTargetProps("chapter", `ch${i}`, i)), {
        kind: "chapter",
        x: i,
      }),
    );
    show({ hits: many });
    const more = chipFor(/More targets/);
    fireEvent.pointerDown(more, { pointerType: "touch" });
    fireEvent.pointerUp(more, { pointerType: "touch" });
    fireEvent.click(chipFor(/Chapter, 00:00\.000/), { detail: 1 });
    expect(router.choose).toHaveBeenLastCalledWith(0, "virtual");

    cleanup();
    vi.mocked(router.choose).mockClear();
    show();
    const chip = chipFor(/Envelope point/);
    fireEvent.pointerDown(chip, { pointerType: "mouse", button: 2 });
    fireEvent.pointerUp(chip, { pointerType: "mouse", button: 2 });
    fireEvent.click(chip, { detail: 1 });
    expect(router.choose).toHaveBeenLastCalledWith(1, "virtual");
  });

  it("clears unconsumed pointerType after a same-chip lift without a click", async () => {
    show();
    const chip = chipFor(/Envelope point/);
    fireEvent.pointerDown(chip, { pointerType: "touch", button: 0 });
    fireEvent.pointerUp(chip, { pointerType: "touch" });
    await act(
      () =>
        new Promise<void>((resolve) => {
          window.setTimeout(resolve, 0);
        }),
    );
    fireEvent.click(chip, { detail: 1 });
    expect(router.choose).toHaveBeenCalledWith(1, "virtual");
  });

  it("treats a click with no press inside the chooser as assistive technology", () => {
    show();
    fireEvent.click(chipFor(/Envelope point/), { detail: 1 });
    expect(router.choose).toHaveBeenCalledWith(1, "virtual");
  });

  it("memoizes chooserTargetsOf on view.hits", () => {
    const spy = vi.spyOn(chooserTargets, "chooserTargetsOf");
    try {
      const { rerender } = show();
      expect(spy).toHaveBeenCalledTimes(1);
      rerender(tree({ over: 0, fingerDown: false }));
      expect(spy).toHaveBeenCalledTimes(1);
      rerender(tree({ hits: [...view.hits], over: null, fingerDown: true }));
      expect(spy).toHaveBeenCalledTimes(2);
    } finally {
      spy.mockRestore();
    }
  });

  it("keeps the compat mousedown of a chip press from reaching the timeline", () => {
    show();
    const chip = chipFor(/Trim start/);
    expect(fireEvent.pointerDown(chip, { pointerType: "touch" })).toBe(false);
    const layer = document.querySelector(".timeline-chooser-layer");
    expect(fireEvent.pointerDown(layer as Element)).toBe(true);
  });

  it("commits once when the same chip is activated twice", () => {
    show();
    const chip = chipFor(/Trim start/);
    fireEvent.click(chip, { detail: 0 });
    fireEvent.click(chip, { detail: 0 });
    expect(router.choose).toHaveBeenCalledOnce();
  });

  it("closes on Escape and when focus leaves the fan to an outside control, and not on null blur or pick", async () => {
    show();
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    fireEvent.keyDown(window, { key: "Escape" });
    expect(router.close).toHaveBeenCalledOnce();
    vi.mocked(router.close).mockClear();
    cleanup();

    render(
      <>
        {tree()}
        <button type="button">Outside</button>
      </>,
    );
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    fireEvent.blur(firstItem(chips()), { relatedTarget: null });
    expect(router.close).not.toHaveBeenCalled();
    fireEvent.blur(firstItem(chips()), {
      relatedTarget: screen.getByRole("button", { name: "Outside" }),
    });
    expect(router.close).toHaveBeenCalledOnce();
    vi.mocked(router.close).mockClear();
    cleanup();

    show();
    fireEvent.click(chipFor(/Trim start/));
    expect(router.close).not.toHaveBeenCalled();
  });

  it("closes once on forward Tab out of the portaled chooser", async () => {
    const user = userEvent.setup();
    render(
      <>
        <button type="button">Before</button>
        {tree()}
      </>,
    );
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    await user.tab();
    expect(router.close).toHaveBeenCalledOnce();
  });

  it("moves between chips with the arrow keys", async () => {
    show();
    await waitFor(() => expect(chips()[0]).toHaveFocus());
    fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(chips()[1]).toHaveFocus();
  });

  it("closes from a press on the dimmed timeline, and keeps the native menu from opening", () => {
    show();
    const scrim = document.querySelector(".timeline-create-scrim");
    fireEvent.pointerDown(scrim as Element);
    expect(router.close).toHaveBeenCalledOnce();
    expect(fireEvent.contextMenu(scrim as Element)).toBe(false);
  });

  it("has no axe violations while open", async () => {
    show();
    await expectNoA11yViolations(
      document.querySelector(".timeline-chooser-layer") as HTMLElement,
    );
  });
});

import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { type PageInterrupt, pageInterrupts } from "../test/pageInterrupts";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { OverviewStrip } from "./OverviewStrip";
import * as stories from "./OverviewStrip.stories";

function setup(over: Partial<Parameters<typeof OverviewStrip>[0]> = {}) {
  const onSeek = vi.fn();
  const onScrub = vi.fn();
  const view = render(
    <OverviewStrip
      height={64}
      label="Episode overview"
      playhead={0.25}
      duration={200}
      onSeek={onSeek}
      onScrub={onScrub}
      {...over}
    />,
  );
  const strip = screen.getByRole("slider", { name: "Episode overview" });
  vi.spyOn(strip, "getBoundingClientRect").mockReturnValue({
    left: 100,
    width: 400,
    right: 500,
    top: 0,
    bottom: 64,
    height: 64,
    x: 100,
    y: 0,
    toJSON: () => ({}),
  });
  return { onSeek, onScrub, strip, ...view };
}

describe("OverviewStrip seeking", () => {
  afterEach(() => vi.useRealTimers());

  it("is a slider with the time as its text when it can seek", () => {
    const { strip } = setup();
    expect(strip).toHaveAttribute("aria-valuemin", "0");
    expect(strip).toHaveAttribute("aria-valuemax", "200");
    expect(strip).toHaveAttribute("aria-valuenow", "50");
    expect(strip).toHaveAttribute("aria-valuetext", "0:50 of 3:20");
    expect(strip).toHaveAttribute("tabindex", "0");
  });

  it("reads whole seconds so the value does not churn every frame", () => {
    const { strip } = setup({ playhead: 0.123456, duration: 200.4 });
    expect(strip).toHaveAttribute("aria-valuenow", "25");
    expect(strip).toHaveAttribute("aria-valuemax", "200");
    expect(strip).toHaveAttribute("aria-valuetext", "0:25 of 3:20");
  });

  it("is a plain image when it could seek but has no duration yet", () => {
    render(
      <OverviewStrip
        height={64}
        label="Episode overview"
        duration={0}
        onSeek={vi.fn()}
      />,
    );
    expect(screen.getByRole("img", { name: "Episode overview" })).toBeVisible();
    expect(screen.queryByRole("slider")).toBeNull();
  });

  it("stays a plain image without onSeek", () => {
    render(<OverviewStrip height={48} label="Episode overview" />);
    expect(screen.getByRole("img", { name: "Episode overview" })).toBeVisible();
    expect(screen.queryByRole("slider")).toBeNull();
  });

  it("seeks to the clicked ratio", () => {
    const { strip, onSeek } = setup();
    fireEvent.click(strip, { clientX: 300, detail: 1 });
    expect(onSeek.mock.calls).toEqual([[0.5]]);
  });

  it("seeks to the latest move per frame and flushes the final move before the release click", () => {
    vi.useFakeTimers();
    const { strip, onSeek } = setup();
    fireEvent.pointerDown(strip, { pointerId: 1, clientX: 140 });
    fireEvent.pointerMove(strip, { pointerId: 1, clientX: 200 });
    fireEvent.pointerMove(strip, { pointerId: 1, clientX: 400 });
    expect(onSeek).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersToNextFrame();
    });
    expect(onSeek.mock.calls).toEqual([[0.75]]);
    fireEvent.pointerMove(strip, { pointerId: 1, clientX: 300 });
    fireEvent.pointerUp(strip, { pointerId: 1, clientX: 300 });
    fireEvent.click(strip, { clientX: 300, detail: 1 });
    act(() => {
      vi.advanceTimersToNextFrame();
    });
    expect(onSeek.mock.calls).toEqual([[0.75], [0.5]]);
  });

  it("puts the playhead back on Escape even when another move was queued", () => {
    vi.useFakeTimers();
    const { strip, onSeek } = setup();
    fireEvent.pointerDown(strip, { pointerId: 1, clientX: 200 });
    fireEvent.pointerMove(strip, { pointerId: 1, clientX: 400 });
    act(() => {
      vi.advanceTimersToNextFrame();
    });
    fireEvent.pointerMove(strip, { pointerId: 1, clientX: 450 });
    fireEvent.keyDown(document.body, { key: "Escape" });
    fireEvent.pointerUp(strip, { pointerId: 1, clientX: 450 });
    act(() => {
      vi.advanceTimersToNextFrame();
    });
    expect(onSeek.mock.calls).toEqual([[0.75], [0.25]]);
  });

  it("discards a pending seek when the same pointer starts another drag", () => {
    vi.useFakeTimers();
    const { strip, onSeek } = setup();
    fireEvent.pointerDown(strip, { pointerId: 1, clientX: 200 });
    fireEvent.pointerMove(strip, { pointerId: 1, clientX: 400 });
    fireEvent.pointerDown(strip, { pointerId: 1, clientX: 300 });
    act(() => {
      vi.advanceTimersToNextFrame();
    });
    expect(onSeek).not.toHaveBeenCalled();
    fireEvent.pointerMove(strip, { pointerId: 1, clientX: 260 });
    fireEvent.pointerUp(strip, { pointerId: 1, clientX: 260 });
    expect(onSeek.mock.calls).toEqual([[0.4]]);
  });

  it.each([
    ["ArrowRight", false, 0.255],
    ["ArrowLeft", false, 0.245],
    ["ArrowRight", true, 0.275],
    ["ArrowLeft", true, 0.225],
    ["Home", false, 0],
    ["End", false, 1],
  ])("seeks on %s (shift %s) to %s", (key, shiftKey, fraction) => {
    const { strip, onSeek } = setup();
    fireEvent.keyDown(strip, { key, shiftKey });
    expect(onSeek).toHaveBeenCalledTimes(1);
    expect(onSeek.mock.calls[0]?.[0]).toBeCloseTo(fraction, 6);
  });
});

describe("OverviewStrip touch box", () => {
  it("keeps the slider on the root and draws the strip in an inner face", () => {
    const { strip } = setup({ height: 16 });
    expect(strip).toHaveClass("sys-overview--16", "sys-overview--seek");
    const face = strip.querySelector(":scope > .sys-overview-face");
    expect(face).not.toBeNull();
    expect(face?.querySelector("svg")).not.toBeNull();
  });
});

describe("OverviewStrip bars", () => {
  afterEach(() => vi.unstubAllGlobals());

  const peaks = Array.from({ length: 512 }, (_, i) => (i === 300 ? 1 : 0.2));
  const bars = (view: HTMLElement) =>
    view.querySelectorAll("rect.sys-overview-peak");

  it("draws one bar per pixel of the strip, keeping the loudest of each run", () => {
    stubResizeObserver();
    const { container } = render(
      <OverviewStrip height={32} label="Episode overview" peaks={peaks} />,
    );
    expect(bars(container)).toHaveLength(512);
    const strip = container.querySelector(".sys-overview") as HTMLElement;
    act(() =>
      FakeResizeObserver.of(strip).fire(strip, {
        contentRect: { width: 100 } as DOMRectReadOnly,
      }),
    );
    const drawn = [...bars(container)];
    expect(drawn).toHaveLength(100);
    expect(
      Math.max(...drawn.map((bar) => Number(bar.getAttribute("height")))),
    ).toBe(1);
  });

  it("scales the view box, selection and ticks to the bars it drew", () => {
    stubResizeObserver();
    const { container } = render(
      <OverviewStrip
        height={32}
        label="Episode overview"
        peaks={peaks}
        selection={[0.5, 0.75]}
        ticks={[{ at: 0.25, kind: "chapter" }]}
      />,
    );
    const strip = container.querySelector(".sys-overview") as HTMLElement;
    act(() =>
      FakeResizeObserver.of(strip).fire(strip, {
        contentRect: { width: 100.6 } as DOMRectReadOnly,
      }),
    );
    expect(container.querySelector("svg")).toHaveAttribute(
      "viewBox",
      "0 0 101 1",
    );
    const selection = container.querySelector(".sys-overview-selection");
    expect(selection).toHaveAttribute("x", "50.5");
    expect(selection).toHaveAttribute("width", "25.25");
    expect(container.querySelector(".sys-overview-tick")).toHaveAttribute(
      "x1",
      "25.25",
    );
    expect(bars(container)).toHaveLength(101);
  });

  it("draws a flat line when there are no peaks", () => {
    const { container } = render(
      <OverviewStrip height={32} label="Episode overview" />,
    );
    const flat = bars(container);
    expect(flat).toHaveLength(1);
    expect(container.querySelector("svg")).toHaveAttribute(
      "viewBox",
      "0 0 1 1",
    );
  });

  it("keeps every column when the strip is wider than the peaks", () => {
    stubResizeObserver();
    const { container } = render(
      <OverviewStrip height={32} label="Episode overview" peaks={peaks} />,
    );
    const strip = container.querySelector(".sys-overview") as HTMLElement;
    act(() =>
      FakeResizeObserver.of(strip).fire(strip, {
        contentRect: { width: 900 } as DOMRectReadOnly,
      }),
    );
    expect(bars(container)).toHaveLength(512);
  });
});

describe("OverviewStrip while the playhead moves", () => {
  it("keeps the marks it drew, and draws them again when they change", () => {
    let reads = 0;
    const tick = (at: number, kind: "comment" | "suggestion") => ({
      kind,
      get at() {
        reads += 1;
        return at;
      },
    });
    const ticks = [tick(0.1, "comment"), tick(0.5, "suggestion")];
    const peaks = [0.2, 0.9];
    Object.defineProperty(peaks, 0, {
      get() {
        reads += 1;
        return 0.2;
      },
    });
    const strip = (playhead: number, shown = ticks, heights = peaks) => (
      <OverviewStrip
        height={64}
        label="Episode overview"
        playhead={playhead}
        ticks={shown}
        peaks={heights}
      />
    );
    const { container, rerender } = render(strip(0.25));
    const marks = (name: string) =>
      container.querySelectorAll(`.sys-overview-${name}`).length;
    expect([marks("dot"), marks("tick"), marks("peak")]).toEqual([1, 1, 2]);
    reads = 0;
    rerender(strip(0.26));
    expect(reads).toBe(0);
    expect(
      container.querySelector<HTMLElement>(".sys-overview-playhead")?.style
        .insetInlineStart,
    ).toBe("26%");
    rerender(strip(0.26, [...ticks, tick(0.7, "comment")]));
    expect(marks("dot")).toBe(2);
    rerender(strip(0.26, ticks, [0.2, 0.9, 0.5]));
    expect(marks("peak")).toBe(3);
  });

  it("keeps 500 SVG line nodes untouched across 60 fps playhead updates while updating ARIA and passing axe", async () => {
    let reads = 0;
    const ticks = Array.from({ length: 500 }, (_, i) => {
      const at = (i + 1) / 501;
      return {
        kind: "suggestion" as const,
        get at() {
          reads += 1;
          return at;
        },
      };
    });
    const peaks = Array.from({ length: 200 }, (_, i) => ((i % 10) + 1) / 10);
    const onSeek = vi.fn();
    const { container, rerender } = render(
      <OverviewStrip
        height={32}
        label="Episode overview"
        playhead={0.1}
        duration={200}
        ticks={ticks}
        peaks={peaks}
        onSeek={onSeek}
      />,
    );
    const svgBefore = container.querySelector("svg");
    const firstLineBefore = container.querySelector("line.sys-overview-tick");
    expect(container.querySelectorAll("line.sys-overview-tick")).toHaveLength(
      500,
    );
    reads = 0;

    for (let f = 1; f <= 60; f++) {
      rerender(
        <OverviewStrip
          height={32}
          label="Episode overview"
          playhead={0.1 + f * 0.01}
          duration={200}
          ticks={ticks}
          peaks={peaks}
          onSeek={onSeek}
        />,
      );
    }
    expect(reads).toBe(0);
    expect(container.querySelector("svg")).toBe(svgBefore);
    expect(container.querySelector("line.sys-overview-tick")).toBe(
      firstLineBefore,
    );
    const slider = screen.getByRole("slider", { name: "Episode overview" });
    expect(slider).toHaveAttribute("aria-valuenow", "140");
    expect(slider).toHaveAttribute("aria-valuetext", "2:20 of 3:20");
    expect(
      container.querySelector<HTMLElement>(".sys-overview-playhead")?.style
        .insetInlineStart,
    ).toBe("70%");
    await expectNoA11yViolations(container);
  });
});

describe("OverviewStrip drag interrupted by the page", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it.each(["blur", "pagehide", "hidden"] as PageInterrupt[])(
    "puts the playhead back on %s and seeks nothing on the release",
    (kind) => {
      vi.useFakeTimers();
      const { strip, onSeek, onScrub } = setup();
      fireEvent.pointerDown(strip, { pointerId: 1, clientX: 200 });
      fireEvent.pointerMove(strip, { pointerId: 1, clientX: 400 });
      act(() => {
        vi.advanceTimersToNextFrame();
      });
      fireEvent.pointerMove(strip, { pointerId: 1, clientX: 450 });
      pageInterrupts[kind]();
      fireEvent.pointerUp(strip, { pointerId: 1, clientX: 450 });
      act(() => {
        vi.advanceTimersToNextFrame();
      });
      expect(onSeek.mock.calls).toEqual([[0.75], [0.25]]);
      expect(onScrub.mock.calls).toEqual([["start"], ["cancel"]]);
      fireEvent.pointerDown(strip, { pointerId: 1, clientX: 200 });
      fireEvent.pointerMove(strip, { pointerId: 1, clientX: 300 });
      fireEvent.pointerUp(strip, { pointerId: 1, clientX: 300 });
      act(() => {
        vi.advanceTimersToNextFrame();
      });
      expect(onScrub.mock.calls).toEqual([["start"], ["cancel"], ["start"]]);
      expect(onSeek.mock.calls.at(-1)).toEqual([0.5]);
    },
  );
});

describe("OverviewStrip stories", () => {
  setProjectAnnotations(preview);
  const composed = composeStories(stories);
  const canvases: HTMLElement[] = [];

  afterEach(() => {
    for (const canvas of canvases.splice(0)) canvas.remove();
  });

  async function show(name: keyof typeof composed) {
    const canvasElement = document.body.appendChild(
      document.createElement("div"),
    );
    canvases.push(canvasElement);
    await composed[name].run({ canvasElement });
    return { canvasElement, canvas: within(canvasElement) };
  }

  async function strip(name: keyof typeof composed) {
    const { canvas } = await show(name);
    return canvas.getByRole("img", { name: "Episode overview" });
  }

  it.each([
    ["Edit16", "sys-overview--16"],
    ["Review32", "sys-overview--32"],
    ["CardStatic48", "sys-overview--48"],
    ["Player64", "sys-overview--64"],
  ] as const)("%s has its height class", async (name, height) => {
    expect(await strip(name)).toHaveClass(height);
  });

  it("places the viewport, the selection and the playhead", async () => {
    const edit = await strip("Edit16");
    expect(
      edit.querySelector(".sys-overview-viewport")?.getAttribute("style"),
    ).toContain("30%");
    expect(edit.querySelector(".sys-overview-selection")).not.toBeNull();
    const player = await strip("Player64");
    expect(
      player.querySelector(".sys-overview-playhead")?.getAttribute("style"),
    ).toContain("40%");
    const card = await strip("CardStatic48");
    expect(card.querySelector(".sys-overview-playhead")).toBeNull();
  });

  it("draws suggestions as dots and the other marks as ticks", async () => {
    const review = await strip("Review32");
    expect(review.querySelectorAll(".sys-overview-dot")).toHaveLength(2);
    expect(review.querySelectorAll("line.sys-overview-tick")).toHaveLength(4);
    expect(review.querySelectorAll(".is-current")).toHaveLength(1);
  });
});

import { afterEach, describe, expect, it, vi } from "vitest";
import {
  forcedColors,
  frame,
  hitAt,
  mount,
  mouse,
  one,
  rect,
  systemColor,
  unmount,
} from "../test/timelineBrowser";
import { ALL_KINDS, DENSE, NESTED, STACKED_START, WIDE } from "./laneFixtures";
import {
  type LaneMarker,
  MarkerLane,
  type MarkerLaneProps,
} from "./MarkerLane";
import { Ruler } from "./Ruler";

afterEach(unmount);

async function render(
  markers: readonly LaneMarker[],
  width: number,
  props: Partial<MarkerLaneProps> = {},
) {
  const view = {
    start: 0,
    pxPerSecond: 6,
    width,
    duration: 3130,
    ...props,
  };
  await mount(
    <>
      <Ruler
        start={view.start}
        pxPerSecond={view.pxPerSecond}
        width={view.width}
        duration={view.duration}
        playhead={view.start + 4}
        onSeek={() => {}}
      />
      <MarkerLane
        markers={markers}
        authoritativeMarkers={markers}
        onSelect={() => {}}
        onDragStart={() => true}
        onDrag={() => {}}
        onDragEnd={() => {}}
        onAddCommit={() => {}}
        onAddCancel={() => {}}
        {...view}
      />
    </>,
    width,
  );
}

const named = (name: string) => {
  const found = [...document.querySelectorAll("button")].find((button) =>
    button.getAttribute("aria-label")?.startsWith(name),
  );
  if (!found) throw new Error(`No button ${name}`);
  return found;
};

const ownerAt = (x: number) => {
  const lane = rect(".sys-markers");
  const el = hitAt(x, lane.top + lane.height / 2);
  return (
    el?.closest("[data-edge]")?.getAttribute("data-edge") ??
    el?.closest("button")?.getAttribute("aria-label") ??
    null
  );
};

function expectNoOverlap() {
  const boxes = [...document.querySelectorAll(".sys-marker-hit")]
    .map((el) => el.getBoundingClientRect())
    .sort((a, b) => a.left - b.left);
  for (let i = 1; i < boxes.length; i++) {
    expect(boxes[i]!.left).toBeGreaterThanOrEqual(boxes[i - 1]!.right - 1);
  }
}

describe("MarkerLane layout", () => {
  it("never overlaps markers, cuts a chapter title at the next one and fits 360 px", async () => {
    await render(ALL_KINDS, 360);
    expectNoOverlap();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(360);
    await render(DENSE, 360);
    expectNoOverlap();
  });

  it("puts markers of a wide lane at the ruler's x", async () => {
    await render(WIDE, 1700);
    const tick = (label: string) =>
      [...document.querySelectorAll<HTMLElement>(".sys-ruler-tick")]
        .find((el) => el.textContent === label)!
        .getBoundingClientRect().left;
    const chapter = named("Chapter Fourth minute").closest(".sys-marker")!;
    expect(chapter.getBoundingClientRect().left).toBeCloseTo(tick("4:00"), 0);
  });

  it.each([
    { start: 0, pxPerSecond: 4 },
    { start: 95, pxPerSecond: 60 },
  ])(
    "lets a pointer reach a chapter nested in a clip idea from $start s",
    async (view) => {
      await render(NESTED, 1200, view);
      const chapter = named("Chapter Inside chapter")
        .closest(".sys-marker")!
        .getBoundingClientRect();
      expect(chapter.left).toBeCloseTo(
        (100 - view.start) * view.pxPerSecond,
        0,
      );
      expect(ownerAt(chapter.left + 6)).toMatch(/^Chapter Inside chapter/);
      expect(ownerAt(chapter.left - 40)).toMatch(/^Clip idea Long clip/);
    },
  );

  it("leaves a selected bracket's start edge reachable beside a +N chip", async () => {
    await render(STACKED_START, 900, {
      pxPerSecond: 4,
      selected: ["s-clip"],
      touch: true,
    });
    const edge = rect(".sys-marker-edge[data-edge=start]");
    expect(edge.width).toBeGreaterThanOrEqual(18);
    for (const dx of [1, 9, 16]) expect(ownerAt(edge.left + dx)).toBe("start");
    const chip = named("1 more marker").getBoundingClientRect();
    for (const x of [chip.left + 1, chip.right - 1]) {
      expect(ownerAt(x)).toBe("1 more marker");
    }
  });

  it("keeps the new chapter's name field inside the lane when its time is scrolled away", async () => {
    await render(ALL_KINDS, 640, { start: 100, adding: { at: 12 } });
    const lane = rect(".sys-markers");
    const field = one("input");
    const box = field.getBoundingClientRect();
    expect(box.left).toBeGreaterThanOrEqual(lane.left);
    expect(box.right).toBeLessThanOrEqual(lane.right);
    expect(hitAt(box.left + box.width / 2, box.top + 10)).toBe(field);
  });

  it("draws the drag readout above the dragged chapter", async () => {
    const onDrag = vi.fn();
    await render(ALL_KINDS, 640, { selected: ["ch-interview"], onDrag });
    const box = named("Chapter Interview").getBoundingClientRect();
    const from = { x: box.left + 6, y: box.top + 12 };
    await mouse("mousePressed", from);
    await mouse("mouseMoved", { x: from.x + 30, y: from.y });
    await mouse("mouseMoved", { x: from.x + 60, y: from.y });
    await expect
      .poll(() => document.querySelector(".sys-readout"))
      .toBeTruthy();
    await frame();
    const chip = rect(".sys-readout");
    expect(chip.bottom).toBeLessThanOrEqual(box.top);
    expect(chip.left + chip.width / 2).toBeCloseTo(from.x + 60, -1);
    await mouse("mouseReleased", { x: from.x + 60, y: from.y });
  });

  it("draws the selection ring inside the lane, also under forced colors", async () => {
    for (const forced of ["none", "active"] as const) {
      await forcedColors(forced);
      try {
        await render(ALL_KINDS, 640, { selected: ["sc-joke"] });
        const button = named("Clip idea Best joke");
        const style = getComputedStyle(button);
        expect(style.outlineStyle, forced).toBe("solid");
        const width = Number.parseFloat(style.outlineWidth);
        expect(width).toBeGreaterThan(0);
        expect(
          Number.parseFloat(style.outlineOffset) + width,
          forced,
        ).toBeLessThanOrEqual(0);
        const lane = rect(".sys-markers");
        const box = button.getBoundingClientRect();
        expect(box.top).toBeGreaterThanOrEqual(lane.top);
        expect(box.bottom).toBeLessThanOrEqual(lane.bottom);
      } finally {
        await forcedColors("none");
      }
    }
  });

  it("keeps grips, lines, range bar and hatch visible under forced colors", async () => {
    await forcedColors("active");
    try {
      await render(ALL_KINDS, 640, { selected: ["sc-joke"] });
      const text = systemColor("CanvasText");
      const style = (selector: string) => getComputedStyle(one(selector));
      expect(style(".sys-marker-grip").backgroundColor).toBe(
        systemColor("Highlight"),
      );
      expect(style(".sys-marker-bar").backgroundColor).toBe(text);
      expect(
        style(".sys-marker[data-proposed] .sys-marker-line").backgroundImage,
      ).toContain(text);
      await render(ALL_KINDS, 640);
      expect(
        style(
          ".sys-marker[data-kind=clip]:not([data-proposed]) .sys-marker-line",
        ).backgroundColor,
      ).toBe(text);
    } finally {
      await forcedColors("none");
    }
  });
});

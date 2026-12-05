import { afterEach, describe, expect, it, vi } from "vitest";
import {
  type Box,
  coachObstacleElements,
  coachObstacles,
  placeTrimHint,
  trimInnerView,
  visibleLanes,
} from "./trimHintPlace";

const box = (
  left: number,
  top: number,
  right: number,
  bottom: number,
): Box => ({
  left,
  top,
  right,
  bottom,
});
const view = box(64, 150, 380, 600);
const tip = { width: 194, height: 52 };
const gap = 4;
const base = { view, tip, handle: 8, gap };

describe("placeTrimHint", () => {
  it("hangs above the clip at its start", () => {
    expect(placeTrimHint({ ...base, clip: box(100, 300, 400, 352) })).toEqual({
      left: 100,
      top: 244,
    });
  });

  it("goes below when the ruler row is above the clip", () => {
    expect(placeTrimHint({ ...base, clip: box(100, 160, 400, 212) })).toEqual({
      left: 100,
      top: 216,
    });
  });

  it("pulls back to the visible edge when the clip starts under the headers", () => {
    expect(
      placeTrimHint({ ...base, clip: box(-300, 300, 400, 352) })?.left,
    ).toBe(64);
  });

  it("pulls back from the right edge when the clip starts near it", () => {
    expect(
      placeTrimHint({ ...base, clip: box(360, 300, 900, 352) })?.left,
    ).toBe(380 - 194);
  });

  it("goes over the clip past its handle when neither side has room", () => {
    const tight = box(64, 150, 380, 240);
    expect(
      placeTrimHint({ ...base, view: tight, clip: box(100, 160, 400, 232) }),
    ).toEqual({ left: 112, top: 164 });
  });

  it("never lies over the start handle, even where the view edge would pull it back onto it", () => {
    const tight = box(64, 150, 380, 240);
    expect(
      placeTrimHint({ ...base, view: tight, clip: box(350, 160, 900, 232) }),
    ).toBeNull();
  });

  it("returns null when no spot shows the whole tip", () => {
    expect(
      placeTrimHint({
        ...base,
        view: box(64, 150, 380, 210),
        clip: box(100, 160, 400, 200),
      }),
    ).toBeNull();
  });

  it("returns null when the tip is wider than the view", () => {
    expect(
      placeTrimHint({
        ...base,
        view: box(64, 150, 200, 600),
        clip: box(100, 300, 400, 352),
      }),
    ).toBeNull();
  });

  it("returns null when the clip lies wholly under the headers", () => {
    const narrow = box(64, 150, 380, 240);
    expect(
      placeTrimHint({ ...base, view: narrow, clip: box(-400, 160, 60, 232) }),
    ).toBeNull();
  });

  it("refuses an inner spot the view edge pulls back into the handle's strip", () => {
    expect(
      placeTrimHint({
        ...base,
        clip: box(180, 160, 900, 232),
        view: box(64, 150, 380, 240),
      }),
    ).toBeNull();
  });

  it("fits exactly against each edge of the view", () => {
    const v = box(64, 150, 380, 600);
    expect(
      placeTrimHint({ ...base, clip: box(100, 206, 400, 258), view: v }),
    ).toEqual({ left: 100, top: 150 });
    expect(
      placeTrimHint({ ...base, clip: box(100, 150, 400, 194), view: v }),
    ).toEqual({ left: 100, top: 198 });
    expect(
      placeTrimHint({ ...base, clip: box(100, 400, 400, 544), view: v }),
    ).toEqual({ left: 100, top: 344 });
    expect(
      placeTrimHint({ ...base, clip: box(100, 604, 400, 640), view: v }),
    ).toEqual({ left: 100, top: 548 });
    expect(
      placeTrimHint({ ...base, clip: box(100, 100, 400, 146), view: v }),
    ).toEqual({ left: 100, top: 150 });
    expect(
      placeTrimHint({ ...base, clip: box(100, 160, 400, 544), view: v }),
    ).toEqual({ left: 100, top: 548 });
    expect(
      placeTrimHint({ ...base, clip: box(100, 700, 400, 800), view: v }),
    ).toBeNull();
  });

  it("fits the over-the-clip spot exactly against the view's top and bottom", () => {
    const clip = box(100, 160, 400, 232);
    expect(
      placeTrimHint({ ...base, view: box(64, 150, 380, 215), clip }),
    ).toBeNull();
    expect(
      placeTrimHint({ ...base, view: box(64, 150, 380, 216), clip }),
    ).toEqual({ left: 112, top: 164 });
    expect(
      placeTrimHint({
        ...base,
        view: box(64, 164, 380, 230),
        clip: box(100, 160, 400, 232),
      }),
    ).toEqual({ left: 112, top: 164 });
  });
});

describe("placeTrimHint obstacles", () => {
  const clip = box(100, 300, 400, 352);
  const aboveSpot = box(100, 244, 294, 296);
  const belowSpot = box(100, 356, 294, 408);

  it("matches today's output when no obstacles are given", () => {
    expect(placeTrimHint({ ...base, clip })).toEqual({ left: 100, top: 244 });
    expect(placeTrimHint({ ...base, clip, obstacles: [] })).toEqual({
      left: 100,
      top: 244,
    });
  });

  it("goes below when an obstacle covers the above spot", () => {
    expect(placeTrimHint({ ...base, clip, obstacles: [aboveSpot] })).toEqual({
      left: 100,
      top: 356,
    });
  });

  it("goes inside, past the handle, when obstacles cover above and below", () => {
    const at = placeTrimHint({
      ...base,
      clip,
      obstacles: [aboveSpot, belowSpot],
    });
    expect(at).toEqual({ left: 112, top: 304 });
    expect(at!.left).toBeGreaterThanOrEqual(clip.left + base.handle);
  });

  it("returns null when all three spots are blocked", () => {
    expect(
      placeTrimHint({
        ...base,
        clip,
        obstacles: [aboveSpot, belowSpot, box(112, 304, 306, 356)],
      }),
    ).toBeNull();
  });

  it("treats an obstacle that only touches the tip's edge as clear", () => {
    expect(
      placeTrimHint({ ...base, clip, obstacles: [box(294, 244, 380, 296)] }),
    ).toEqual({ left: 100, top: 244 });
    expect(
      placeTrimHint({ ...base, clip, obstacles: [box(100, 200, 294, 244)] }),
    ).toEqual({ left: 100, top: 244 });
  });
});

const rectOf = (left: number, top: number, right: number, bottom: number) =>
  ({
    left,
    top,
    right,
    bottom,
    x: left,
    y: top,
    width: right - left,
    height: bottom - top,
  }) as DOMRect;

function lanes() {
  document.body.innerHTML = `
    <div class="timeline-scroll">
      <div class="track-headers"></div>
      <div class="timeline-ruler"></div>
      <div class="marker-lane"></div>
      <div id="clip"></div>
    </div>`;
  const boxes: Record<string, DOMRect> = {
    "timeline-scroll": rectOf(0, 96, 390, 600),
    "track-headers": rectOf(0, 96, 56, 600),
    "timeline-ruler": rectOf(56, 96, 390, 120),
    "marker-lane": rectOf(56, 120, 390, 144),
  };
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
    function (this: Element) {
      const key = [...this.classList].find((c) => boxes[c]);
      return key ? boxes[key] : rectOf(0, 0, 0, 0);
    },
  );
  const scroller = document.querySelector(".timeline-scroll") as HTMLElement;
  Object.defineProperty(scroller, "clientWidth", { value: 375 });
  Object.defineProperty(scroller, "clientHeight", { value: 489 });
  return document.getElementById("clip") as HTMLElement;
}

describe("visibleLanes", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  it("starts right of the track headers and under the sticky ruler and marker rows", () => {
    const view = visibleLanes(lanes(), 8);
    expect(view.left).toBe(64);
    expect(view.top).toBe(152);
  });

  it("stops at the scroller's own right and bottom edges, margin in", () => {
    const view = visibleLanes(lanes(), 8);
    expect(view.right).toBe(367);
    expect(view.bottom).toBe(577);
  });

  it("is the screen, margin in, for a clip outside any timeline scroller", () => {
    document.body.innerHTML = '<div id="clip"></div>';
    vi.stubGlobal("innerWidth", 360);
    vi.stubGlobal("innerHeight", 700);
    const view = visibleLanes(document.getElementById("clip")!, 8);
    expect(view).toEqual({ left: 8, top: 8, right: 352, bottom: 692 });
    vi.unstubAllGlobals();
  });

  it("starts under the ruler when no marker row is drawn", () => {
    document.body.innerHTML = `<div class="timeline-scroll"><div class="timeline-ruler"></div><div id="clip"></div></div>`;
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
      function (this: Element) {
        if (this.classList.contains("timeline-scroll"))
          return rectOf(0, 96, 390, 600);
        if (this.classList.contains("timeline-ruler"))
          return rectOf(0, 96, 390, 120);
        return rectOf(0, 0, 0, 0);
      },
    );
    const scroller = document.querySelector(".timeline-scroll") as HTMLElement;
    Object.defineProperty(scroller, "clientWidth", { value: 390 });
    Object.defineProperty(scroller, "clientHeight", { value: 504 });
    expect(visibleLanes(document.getElementById("clip")!, 8).top).toBe(128);
  });

  it("starts at the scroller's own top left without headers or sticky rows", () => {
    document.body.innerHTML = `<div class="timeline-scroll"><div id="clip"></div></div>`;
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
      function (this: Element) {
        return this.classList.contains("timeline-scroll")
          ? rectOf(20, 30, 390, 600)
          : rectOf(0, 0, 0, 0);
      },
    );
    const scroller = document.querySelector(".timeline-scroll") as HTMLElement;
    Object.defineProperty(scroller, "clientWidth", { value: 370 });
    Object.defineProperty(scroller, "clientHeight", { value: 570 });
    const view = visibleLanes(document.getElementById("clip")!, 8);
    expect([view.left, view.top]).toEqual([28, 38]);
  });
});

describe("coach tip obstacles", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  const mockRects = (r: DOMRect) =>
    vi
      .spyOn(Element.prototype, "getBoundingClientRect")
      .mockImplementation(function (this: Element) {
        return this.classList.contains("edit-corner") ? r : rectOf(0, 0, 0, 0);
      });

  it("finds the phone lanes' corner", () => {
    document.body.innerHTML = `<div class="phone-edit-lanes"><div class="edit-corner" id="c"></div><div><div id="clip"></div></div></div>`;
    expect(coachObstacleElements(document.getElementById("clip")!)[0]?.id).toBe(
      "c",
    );
  });

  it("finds the desktop timeline column's corner", () => {
    document.body.innerHTML = `<div class="edit-timeline-col"><div class="edit-corner" id="c"></div><div id="clip"></div></div>`;
    expect(coachObstacleElements(document.getElementById("clip")!)[0]?.id).toBe(
      "c",
    );
  });

  it("ignores a corner inside a tools sheet", () => {
    document.body.innerHTML = `<div class="phone-edit-lanes"><div class="tools-sheet"><div class="edit-corner"></div></div><div id="clip"></div></div>`;
    expect(coachObstacleElements(document.getElementById("clip")!)).toEqual([]);
  });

  it("is null for a clip outside any lanes surface", () => {
    document.body.innerHTML = `<div class="edit-corner"></div><div id="clip"></div>`;
    expect(coachObstacleElements(document.getElementById("clip")!)).toEqual([]);
  });

  it("gives the corner's whole rect as one obstacle", () => {
    document.body.innerHTML = `<div class="phone-edit-lanes"><div class="edit-corner"></div><div id="clip"></div></div>`;
    mockRects(rectOf(10, 20, 110, 70));
    expect(coachObstacles(document.getElementById("clip")!)).toEqual([
      { left: 10, top: 20, right: 110, bottom: 70 },
    ]);
  });

  it("drops a corner with no area, as a folded frame hides it", () => {
    document.body.innerHTML = `<div class="phone-edit-lanes"><div class="edit-corner"></div><div id="clip"></div></div>`;
    mockRects(rectOf(0, 0, 0, 0));
    expect(coachObstacles(document.getElementById("clip")!)).toEqual([]);
  });

  it("finds the same workspace's floating bar and selected trim and fade handles, not an unselected clip's handles", () => {
    document.body.innerHTML = `
      <div class="edit-workspace">
        <div class="edit-timeline-col">
          <div class="timeline-scroll">
            <div class="clip-block selected" id="clip">
              <button class="fade-corner in" id="fade-start"></button>
              <button class="fade-corner out" id="fade-end"></button>
              <button class="trim-handle in" id="start"></button>
              <button class="trim-handle out" id="end"></button>
            </div>
            <div class="clip-block">
              <button class="fade-corner in"></button>
              <button class="trim-handle"></button>
            </div>
          </div>
          <div class="edit-corner" id="corner"></div>
        </div>
        <div class="sys-actions--floating" id="bar"></div>
      </div>
      <div class="edit-workspace"><div class="sys-actions--floating"></div></div>
    `;
    expect(
      coachObstacleElements(document.getElementById("clip")!).map(
        (el) => el.id,
      ),
    ).toEqual(["corner", "bar", "fade-start", "fade-end", "start", "end"]);
  });

  it("includes visible selected fade corners in obstacles and ignores hidden or zero-size ones", () => {
    document.body.innerHTML = `
      <div class="timeline-scroll">
        <div class="clip-block selected" id="clip">
          <button class="fade-corner in" id="fade-visible"></button>
          <button class="fade-corner out" id="fade-hidden" style="visibility:hidden"></button>
          <button class="trim-handle in" id="fade-zero"></button>
        </div>
      </div>`;
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
      function (this: Element) {
        if (this.id === "fade-visible") return rectOf(101, 45, 113, 57);
        if (this.id === "fade-hidden") return rectOf(287, 45, 299, 57);
        return rectOf(0, 0, 0, 0);
      },
    );
    expect(coachObstacles(document.getElementById("clip")!)).toEqual([
      { left: 101, top: 45, right: 113, bottom: 57 },
    ]);
  });

  it("ignores positioned chrome that is not shown", () => {
    document.body.innerHTML = `<div class="phone-edit-lanes"><div class="edit-corner" style="visibility:hidden"></div><div id="clip"></div></div>`;
    mockRects(rectOf(10, 20, 110, 70));
    expect(coachObstacles(document.getElementById("clip")!)).toEqual([]);
  });

  it("is empty when there is no corner", () => {
    document.body.innerHTML = `<div id="clip"></div>`;
    expect(coachObstacles(document.getElementById("clip")!)).toEqual([]);
  });
});

describe("trimInnerView", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = "";
  });

  function clipWithHandles(
    rects: Record<string, DOMRect>,
    hiddenIds: string[] = [],
  ) {
    document.body.innerHTML = `
      <div class="clip-block selected" id="clip">
        <button class="fade-corner in" id="fade-in"></button>
        <button class="fade-corner out" id="fade-out"></button>
        <button class="trim-handle in" id="trim-in"></button>
        <button class="trim-handle out" id="trim-out"></button>
      </div>`;
    for (const id of hiddenIds) {
      document.getElementById(id)!.style.visibility = "hidden";
    }
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
      function (this: Element) {
        return rects[this.id] ?? rectOf(0, 0, 0, 0);
      },
    );
    return document.getElementById("clip")!;
  }

  it("tightens left and right past visible fade corners beyond trim handles", () => {
    const clip = clipWithHandles({
      "trim-in": rectOf(101, 21, 109, 80),
      "trim-out": rectOf(291, 21, 299, 80),
      "fade-in": rectOf(101, 21, 113, 33),
      "fade-out": rectOf(287, 21, 299, 33),
    });
    expect(trimInnerView(clip, box(64, 8, 380, 300))).toEqual({
      left: 113,
      top: 8,
      right: 287,
      bottom: 300,
    });
  });

  it("ignores hidden or zero-width fade corners", () => {
    const clip = clipWithHandles(
      {
        "trim-in": rectOf(101, 21, 109, 80),
        "trim-out": rectOf(291, 21, 299, 80),
        "fade-in": rectOf(0, 0, 0, 0),
        "fade-out": rectOf(240, 21, 252, 33),
      },
      ["fade-out"],
    );
    expect(trimInnerView(clip, box(64, 8, 380, 300))).toEqual({
      left: 109,
      top: 8,
      right: 291,
      bottom: 300,
    });
  });

  it("returns null when fade corners leave no inner span", () => {
    const clip = clipWithHandles({
      "trim-in": rectOf(101, 21, 109, 80),
      "trim-out": rectOf(121, 21, 129, 80),
      "fade-in": rectOf(101, 21, 117, 33),
      "fade-out": rectOf(115, 21, 127, 33),
    });
    expect(trimInnerView(clip, box(64, 8, 380, 300))).toBeNull();
  });
});

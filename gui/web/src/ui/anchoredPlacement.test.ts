import { describe, expect, it } from "vitest";
import {
  areaRects,
  besideReach,
  inlineSizeCaps,
  placeAnchored,
  placeAnchoredExcluding,
  visualViewportBox,
} from "./anchoredPlacement";

const viewport = { left: 0, top: 0, width: 400, height: 800 };
const EDGE = 8;
const GAP = 4;
const options = { margin: EDGE, gap: GAP };
const panel = { width: 240, height: 120 };

describe("placeAnchoredExcluding", () => {
  const view = { left: 0, top: 0, width: 1280, height: 720 };
  const bounds = { left: 0, top: 0, right: 1280, bottom: 720 };
  const bar = { width: 340, height: 40 };
  const word = { left: 1100, top: 112, right: 1160, bottom: 136 };
  const header = { left: 880, top: 48, right: 1280, bottom: 104 };
  const clearance = 8;
  const opts = {
    margin: clearance,
    gap: clearance,
    align: "center",
    prefer: "above",
  } as const;

  it("preserves ordinary placement exactly when the header is clear", () => {
    const lowerWord = { ...word, top: 300, bottom: 324 };
    expect(
      placeAnchoredExcluding(lowerWord, bar, view, [header], bounds, opts),
    ).toEqual(placeAnchored(lowerWord, bar, view, opts));
  });

  it("keeps a first-line bar above the word and left of its header", () => {
    expect(
      placeAnchoredExcluding(word, bar, view, [header], bounds, opts),
    ).toMatchObject({
      left: 532,
      top: 64,
      side: "above",
    });
  });

  it("uses the right corridor when the header meets the left viewport edge", () => {
    expect(
      placeAnchoredExcluding(
        { ...word, left: 100, right: 160 },
        bar,
        view,
        [{ ...header, left: 0, right: 400 }],
        bounds,
        opts,
      ),
    ).toMatchObject({ left: 408, top: 64, side: "above" });
  });

  it("chooses the nearest fitting side, with left winning a tie", () => {
    expect(
      placeAnchoredExcluding(
        { ...word, left: 610, right: 670 },
        bar,
        view,
        [{ ...header, left: 480, right: 800 }],
        bounds,
        opts,
      ),
    ).toMatchObject({ left: 132, top: 64, side: "above" });
  });

  it("moves above a full-width header when neither lateral corridor fits", () => {
    expect(
      placeAnchoredExcluding(
        { ...word, top: 350, bottom: 374 },
        bar,
        view,
        [{ left: 0, top: 300, right: 1280, bottom: 340 }],
        bounds,
        opts,
      ),
    ).toMatchObject({ top: 252, side: "above" });
  });

  it("flips below only when the whole bar cannot fit above or beside", () => {
    expect(
      placeAnchoredExcluding(
        word,
        bar,
        view,
        [{ ...header, left: 0, top: 0 }],
        bounds,
        opts,
      ),
    ).toMatchObject({ top: 144, side: "below", maxHeight: 568 });
  });

  it("keeps the final below placement clear of the header as well as the word", () => {
    expect(
      placeAnchoredExcluding(
        word,
        bar,
        view,
        [{ left: 0, top: 0, right: 1280, bottom: 180 }],
        bounds,
        opts,
      ),
    ).toMatchObject({ top: 188, side: "below" });
  });

  it("respects a visual viewport with nonzero offsets", () => {
    expect(
      placeAnchoredExcluding(
        { left: 1080, top: 170, right: 1140, bottom: 194 },
        bar,
        { left: 200, top: 50, width: 1000, height: 600 },
        [{ left: 900, top: 100, right: 1200, bottom: 160 }],
        bounds,
        opts,
      ),
    ).toMatchObject({ left: 552, top: 122, side: "above" });
  });

  it("does not move above a full-width header into the application's stage chrome", () => {
    expect(
      placeAnchoredExcluding(
        word,
        bar,
        view,
        [{ left: 0, top: 80, right: 1280, bottom: 104 }],
        { left: 0, top: 48, right: 1280, bottom: 640 },
        opts,
      ),
    ).toMatchObject({ top: 144, side: "below", maxHeight: 488 });
  });
});

function anchorAt(left: number, top: number, width = 40, height = 32) {
  return { left, top, right: left + width, bottom: top + height };
}

describe("placeAnchored", () => {
  it("aligns the panel's end edge to the anchor's end and drops below it", () => {
    const placed = placeAnchored(anchorAt(300, 100), panel, viewport, {
      ...options,
      align: "end",
    });
    expect(placed).toMatchObject({ left: 100, top: 136, side: "below" });
  });

  it("clamps inside the left edge when the anchor hugs it", () => {
    const placed = placeAnchored(anchorAt(0, 100), panel, viewport, {
      ...options,
      align: "end",
    });
    expect(placed.left).toBe(8);
  });

  it("clamps inside the right edge when the anchor hugs it", () => {
    const placed = placeAnchored(anchorAt(360, 100), panel, viewport, {
      ...options,
      align: "start",
    });
    expect(placed.left).toBe(400 - 8 - 240);
  });

  it("centres on the anchor and clamps at the edge", () => {
    const centre = placeAnchored(anchorAt(180, 100), panel, viewport, {
      ...options,
      align: "center",
    });
    expect(centre.left).toBe(80);
    const atLeft = placeAnchored(anchorAt(0, 100), panel, viewport, {
      ...options,
      align: "center",
    });
    expect(atLeft.left).toBe(8);
  });

  it("flips above the anchor at the bottom edge", () => {
    const placed = placeAnchored(anchorAt(100, 740), panel, viewport, {
      ...options,
      align: "end",
    });
    expect(placed).toMatchObject({ side: "above", top: 740 - 4 - 120 });
  });

  it("sits above the anchor when asked and there is room", () => {
    const placed = placeAnchored(anchorAt(100, 300), panel, viewport, {
      ...options,
      align: "center",
      prefer: "above",
    });
    expect(placed).toMatchObject({ side: "above", top: 300 - 4 - 120 });
  });

  it("flips below a preferred-above panel when the anchor hugs the top", () => {
    const placed = placeAnchored(anchorAt(100, 20), panel, viewport, {
      ...options,
      align: "center",
      prefer: "above",
    });
    expect(placed).toMatchObject({ side: "below", top: 20 + 32 + 4 });
  });

  describe("clearTop", () => {
    const bar = { width: 240, height: 40 };
    const opts = {
      margin: EDGE,
      gap: EDGE,
      align: "center",
      prefer: "above",
      clearTop: 100,
    } as const;

    it("stays above an anchor at barHeight + gap + margin (56 px for a 40 px bar) below the chrome", () => {
      const placed = placeAnchored(anchorAt(100, 156), bar, viewport, opts);
      expect(placed).toMatchObject({ side: "above", top: 108 });
    });

    it("flips below an anchor within barHeight + gap + margin (56 px for a 40 px bar) of the chrome", () => {
      const placed = placeAnchored(anchorAt(100, 155), bar, viewport, opts);
      expect(placed).toMatchObject({
        side: "below",
        top: 155 + 32 + 8,
        covered: false,
      });
    });

    it("reports covered when neither side clears the chrome", () => {
      const placed = placeAnchored(
        anchorAt(100, 40, 40, 40),
        bar,
        viewport,
        opts,
      );
      expect(placed).toMatchObject({ side: "below", top: 88, covered: true });
    });
  });

  it("keeps the panel below and caps its height when neither side fits it", () => {
    const placed = placeAnchored(
      anchorAt(100, 150),
      { width: 240, height: 900 },
      viewport,
      { ...options, align: "end" },
    );
    expect(placed.side).toBe("below");
    expect(placed.top + placed.maxHeight).toBe(800 - 8);
  });

  it("caps the height on the roomier side and flips when that side is above", () => {
    const placed = placeAnchored(
      anchorAt(100, 600),
      { width: 240, height: 900 },
      viewport,
      { ...options, align: "end" },
    );
    expect(placed.side).toBe("above");
    expect(placed.top).toBe(8);
    expect(placed.maxHeight).toBe(600 - 4 - 8);
  });

  it("caps the width and pins to the left margin when wider than the space on both sides", () => {
    const placed = placeAnchored(
      anchorAt(180, 100),
      { width: 600, height: 120 },
      viewport,
      { ...options, align: "end" },
    );
    expect(placed.left).toBe(8);
    expect(placed.maxWidth).toBe(400 - 16);
  });

  it("works inside an offset visual viewport", () => {
    const zoomed = { left: 50, top: 200, width: 200, height: 300 };
    const placed = placeAnchored(anchorAt(50, 250), panel, zoomed, {
      ...options,
      align: "end",
    });
    expect(placed.left).toBe(58);
    expect(placed.maxWidth).toBe(184);
  });
});

describe("inlineSizeCaps", () => {
  it("sets no inline size when the panel fits above or below", () => {
    const placed = placeAnchored(anchorAt(180, 400), panel, viewport, {
      ...options,
      align: "center",
    });
    expect(inlineSizeCaps(placed, panel)).toBeNull();
  });

  it("caps a vertical placement taller than its room", () => {
    const big = { width: 100, height: 900 };
    const placed = placeAnchored(anchorAt(10, 60), big, viewport, {
      ...options,
      align: "center",
    });
    expect(inlineSizeCaps(placed, big)).not.toBeNull();
  });
});

describe("visualViewportBox", () => {
  function chrome(top: number, rendered: boolean): Element {
    const element = document.createElement("nav");
    element.getBoundingClientRect = () =>
      ({ top: rendered ? top : 0, bottom: rendered ? top + 52 : 0 }) as DOMRect;
    element.getClientRects = () =>
      (rendered
        ? [element.getBoundingClientRect()]
        : []) as unknown as DOMRectList;
    return element;
  }

  it("ends the box at the top of the bottom chrome", () => {
    expect(visualViewportBox(chrome(323, true)).height).toBe(323);
  });

  it("ignores chrome that is not rendered (display: none reads back top 0)", () => {
    const box = visualViewportBox(chrome(323, false));
    expect(box.height).toBe(window.innerHeight);
    expect(box.height).toBeGreaterThan(0);
  });

  it("uses the whole viewport without chrome", () => {
    expect(visualViewportBox(null).height).toBe(window.innerHeight);
  });
});

describe("placeAnchoredExcluding around several rectangles", () => {
  const view = { left: 0, top: 0, width: 844, height: 530 };
  const within = { left: 0, top: 0, right: 844, bottom: 530 };
  const clip = { left: 644, top: 200, right: 744, bottom: 258 };
  const bar = { width: 284, height: 46 };
  const corner = { left: 470.8, top: 251, right: 832, bottom: 305 };
  const opts = {
    margin: EDGE,
    gap: EDGE,
    align: "center",
    prefer: "above",
    clearTop: 160,
  } as const;

  it("drops the bar under the Timeline view corner, beneath its clip, at 844x530", () => {
    expect(
      placeAnchoredExcluding(clip, bar, view, [corner], within, opts),
    ).toMatchObject({ left: 552, top: 313, side: "below" });
  });

  it("slides the bar beside the corner when nothing beneath it holds the bar", () => {
    const tall = { ...corner, bottom: 500 };
    const placed = placeAnchoredExcluding(
      clip,
      bar,
      view,
      [tall],
      within,
      opts,
    );
    expect(placed.left).toBeCloseTo(178.8, 5);
    expect(placed).toMatchObject({ top: 266, side: "below" });
  });

  it("tucks the bar between its clip and the corner on a quarter gap rather than drop it into the Script below", () => {
    const tall = { width: 658, height: 90 };
    const page = { left: 0, top: 0, width: 820, height: 1180 };
    const frame = { left: 0, top: 193, right: 820, bottom: 1068 };
    const lane = { left: 112, top: 253, right: 820, bottom: 404 };
    const tabletCorner = { left: 177.6, top: 508.5, right: 796, bottom: 614.5 };
    const edge = 16;
    const spacious = {
      margin: edge,
      gap: edge,
      align: "center",
      prefer: "above",
      clearTop: 241,
    } as const;
    expect(
      placeAnchoredExcluding(lane, tall, page, [tabletCorner], frame, spacious),
    ).toMatchObject({ left: 137, top: 414.5, side: "below", covered: false });
  });

  it("prefers a spot beside the corner to tucking the bar in", () => {
    const narrow = { width: 200, height: 90 };
    const page = { left: 0, top: 0, width: 820, height: 1180 };
    const frame = { left: 0, top: 193, right: 820, bottom: 1068 };
    const lane = { left: 112, top: 253, right: 820, bottom: 404 };
    const corner = { left: 450, top: 508.5, right: 796, bottom: 614.5 };
    const edge = 16;
    const spacious = {
      margin: edge,
      gap: edge,
      align: "center",
      prefer: "above",
      clearTop: 241,
    } as const;
    expect(
      placeAnchoredExcluding(lane, narrow, page, [corner], frame, spacious),
    ).toMatchObject({ left: 234, top: 420, side: "below", covered: false });
  });

  it("does not tuck the bar in where the quarter gap still leaves no room for it", () => {
    const tall = { width: 658, height: 90 };
    const page = { left: 0, top: 0, width: 820, height: 1180 };
    const frame = { left: 0, top: 193, right: 820, bottom: 1068 };
    const lane = { left: 112, top: 253, right: 820, bottom: 430 };
    const tabletCorner = { left: 177.6, top: 508.5, right: 796, bottom: 614.5 };
    const edge = 16;
    const spacious = {
      margin: edge,
      gap: edge,
      align: "center",
      prefer: "above",
      clearTop: 241,
    } as const;
    expect(
      placeAnchoredExcluding(lane, tall, page, [tabletCorner], frame, spacious)
        .top,
    ).toBeGreaterThan(tabletCorner.bottom);
  });

  it("keeps a bar under the ruler chrome out of the room above the excluded box", () => {
    expect(
      placeAnchoredExcluding(
        { left: 644, top: 170, right: 744, bottom: 190 },
        { width: 600, height: 46 },
        view,
        [{ left: 300, top: 170, right: 844, bottom: 260 }],
        within,
        { ...opts, clearTop: 150 },
      ),
    ).toMatchObject({ left: 236, top: 268, side: "below", covered: false });
  });

  it("clears every rectangle when one corridor is taken by another", () => {
    const sibling = { left: 100, top: 260, right: 400, bottom: 320 };
    expect(
      placeAnchoredExcluding(clip, bar, view, [corner, sibling], within, opts),
    ).toMatchObject({ left: 552, top: 328, side: "below", maxHeight: 194 });
  });

  it("places exactly as placeAnchored when the list is empty or clear", () => {
    const normal = placeAnchored(clip, bar, view, opts);
    expect(placeAnchoredExcluding(clip, bar, view, [], within, opts)).toEqual(
      normal,
    );
    const far = { left: 0, top: 0, right: 100, bottom: 40 };
    expect(
      placeAnchoredExcluding(clip, bar, view, [far], within, opts),
    ).toEqual(normal);
  });

  it("keeps the normal placement where the room below the set is shorter than the bar", () => {
    const high = { left: 644, top: 20, right: 744, bottom: 40 };
    const band = { left: 0, top: 0, right: 844, bottom: 500 };
    expect(
      placeAnchoredExcluding(high, bar, view, [band], within, opts),
    ).toEqual(placeAnchored(high, bar, view, opts));
  });

  it("keeps the normal placement when no position clears the whole set", () => {
    const wall = { left: 0, top: 0, right: 844, bottom: 530 };
    expect(
      placeAnchoredExcluding(clip, bar, view, [wall], within, opts),
    ).toEqual(placeAnchored(clip, bar, view, opts));
  });
});

describe("areaRects", () => {
  const withRect = (rect: DOMRect) => {
    const element = document.createElement("div");
    element.getBoundingClientRect = () => rect;
    return element;
  };

  it("keeps rendered boxes and skips missing and zero-area ones", () => {
    const rects = areaRects([
      null,
      undefined,
      withRect(new DOMRect(0, 0, 0, 40)),
      withRect(new DOMRect(0, 0, 40, 0)),
      withRect(new DOMRect(10, 20, 300, 50)),
    ]);
    expect(rects.map((r) => [r.left, r.top, r.width, r.height])).toEqual([
      [10, 20, 300, 50],
    ]);
  });
});

describe("placeAnchored beside the anchor", () => {
  const view = { left: 0, top: 0, width: 1280, height: 800 };
  const header = { left: 0, top: 200, right: 167, bottom: 272 };
  const tip = { width: 200, height: 68 };
  const side = { ...options, align: "start", prefer: "inline-end" } as const;

  it("sits past the inline-end edge with its top on the anchor's top", () => {
    expect(placeAnchored(header, tip, view, side)).toMatchObject({
      left: header.right + GAP,
      top: header.top,
      side: "inline-end",
    });
  });

  it("mirrors in a right-to-left document", () => {
    const rtl = { left: 1113, top: 200, right: 1280, bottom: 272 };
    expect(placeAnchored(rtl, tip, view, { ...side, rtl: true })).toMatchObject(
      {
        left: rtl.left - GAP - tip.width,
        top: rtl.top,
        side: "inline-end",
      },
    );
  });

  it("flips to inline-start when the end has no room", () => {
    const edge = { left: 1000, top: 200, right: 1272, bottom: 272 };
    expect(placeAnchored(edge, tip, view, side)).toMatchObject({
      left: edge.left - GAP - tip.width,
      side: "inline-start",
    });
  });

  it("falls back to above, then below, when neither inline side has room", () => {
    const tight = { left: 0, top: 200, right: 360, bottom: 272 };
    const narrow = { left: 0, top: 0, width: 400, height: 800 };
    expect(placeAnchored(tight, tip, narrow, side).side).toBe("above");
  });

  it("keeps the panel inside the viewport vertically", () => {
    const low = { left: 0, top: 760, right: 167, bottom: 800 };
    const placed = placeAnchored(low, tip, view, side);
    expect(placed.side).toBe("inline-end");
    expect(placed.top + tip.height).toBeLessThanOrEqual(view.height - EDGE);
  });
});

describe("besideReach", () => {
  const header = { left: 0, top: 160, right: 167, bottom: 206 };

  it("reaches from the anchor's edge across the panel, over the rows of both", () => {
    const tip = { left: 175, top: 162, right: 495, bottom: 202 };
    expect(besideReach(header, tip)).toEqual({
      left: 167,
      right: 495,
      top: 160,
      bottom: 206,
    });
  });

  it("reaches leftward to a panel at the anchor's inline start", () => {
    const tip = { left: 0, top: 150, right: 159, bottom: 260 };
    const mirrored = { left: 167, top: 160, right: 334, bottom: 206 };
    expect(besideReach(mirrored, tip)).toEqual({
      left: 0,
      right: 167,
      top: 150,
      bottom: 260,
    });
  });
});

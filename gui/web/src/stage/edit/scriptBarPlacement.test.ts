import { describe, expect, it } from "vitest";
import type { AnchorRect } from "../../ui/anchoredPlacement";
import {
  placeClearOfExclusion,
  placeScriptBar,
  type ScriptBarInput,
} from "./scriptBarPlacement";

const box = (
  left: number,
  top: number,
  width: number,
  height: number,
): AnchorRect => ({ left, top, right: left + width, bottom: top + height });

const SPACE = 8;
const BAR = { width: 340, height: 40 };
const VIEWPORT = { left: 0, top: 0, width: 1280, height: 800 };
const REGION = box(880, 97, 388, 640);
const CORNER = box(587, 687, 280, 49);

function input(over: Partial<ScriptBarInput> = {}): ScriptBarInput {
  return {
    selection: box(1005, 191, 57, 26),
    anchorLeft: 863.5,
    avoidStart: 0,
    pinned: false,
    panel: BAR,
    viewport: VIEWPORT,
    region: REGION,
    corner: CORNER,
    margin: SPACE,
    gap: SPACE,
    ...over,
  };
}

const meets = (a: AnchorRect, b: AnchorRect) =>
  a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;

const barBox = (at: { left: number; top: number }) =>
  box(at.left, at.top, BAR.width, BAR.height);

describe("placeScriptBar", () => {
  it("hangs below the selection, centred on it, when it fits in the region", () => {
    const at = placeScriptBar(input());
    expect(at.side).toBe("below");
    expect(at.top).toBe(217 + 8);
    expect(at.left + BAR.width / 2).toBeCloseTo(1005 + 57 / 2, 5);
  });

  it("stays inside the viewport at the right edge", () => {
    const at = placeScriptBar(input({ selection: box(1230, 191, 40, 26) }));
    expect(at.left + BAR.width).toBeLessThanOrEqual(1280 - 8);
  });

  it("goes below a selection on the first visible line, never above", () => {
    const at = placeScriptBar(input({ selection: box(905, 97, 22, 26) }));
    expect(at.side).toBe("below");
    expect(at.top).toBeGreaterThanOrEqual(123 + 8);
  });

  it("flips above the selection when the last line has no room below", () => {
    const at = placeScriptBar(input({ selection: box(1005, 690, 57, 26) }));
    expect(at.side).toBe("above");
    expect(at.top + BAR.height).toBe(690 - SPACE);
  });

  it("docks beside the corner when a visible selection fills the region", () => {
    const selection = box(905, 100, 328, 636);
    const at = placeScriptBar(input({ selection, avoid: [selection] }));
    expect(at.side).toBe("dock");
    expect(meets(barBox(at), selection)).toBe(false);
  });

  it("never rises over the Script header when the selection fills the region", () => {
    const at = placeScriptBar(input({ selection: box(905, 110, 328, 626) }));
    expect(at.side).not.toBe("dock");
    expect(at.top).toBeGreaterThanOrEqual(REGION.top);
  });

  it("moves continuously as a visible selection scrolls through a short region", () => {
    const short = box(880, 97, 388, 120);
    const tops = [0, 4, 8, 12, 16, 20, 24, 28, 32, 36].map((scrolled) =>
      placeScriptBar(
        input({ region: short, selection: box(905, 110 - scrolled, 328, 52) }),
      ),
    );
    for (const at of tops) {
      expect(at.side).not.toBe("dock");
      expect(at.top).toBeGreaterThanOrEqual(short.top);
      expect(at.top + BAR.height).toBeLessThanOrEqual(short.bottom);
    }
    const ys = tops.map((at) => at.top);
    ys.slice(1).forEach((y, i) => {
      expect(Math.abs(y - (ys[i] ?? y))).toBeLessThanOrEqual(
        BAR.height + 2 * SPACE,
      );
    });
  });

  it("never meets the selection grown by its knobs, whatever the region height or row", () => {
    const REACH = 24;
    const heights = [96, 120, 160, 200, 260, 320, 440, 640];
    for (const height of heights) {
      const region = box(880, 97, 388, height);
      for (let row = 0; row <= height - 26; row += 13) {
        const words = box(905, 97 + row, 120, 26);
        const grown = box(
          words.left - REACH,
          words.top - REACH,
          words.right - words.left + 2 * REACH,
          words.bottom - words.top + 2 * REACH,
        );
        const at = placeScriptBar(
          input({ region, selection: grown, avoid: [grown] }),
        );
        const label = `height ${height} row ${row}`;
        expect(meets(barBox(at), grown), label).toBe(false);
        if (at.side === "dock")
          expect(meets(barBox(at), CORNER), label).toBe(false);
        else {
          expect(at.top, label).toBeGreaterThanOrEqual(region.top);
          expect(at.top + BAR.height, label).toBeLessThanOrEqual(region.bottom);
        }
      }
    }
  });

  it("goes to the region edge on the side the selection leaves free when the usual gap does not fit", () => {
    const region = box(880, 97, 388, 200);
    const low = box(870, 146, 140, 104);
    const above = placeScriptBar(
      input({ region, selection: low, avoid: [low] }),
    );
    expect(above.top).toBe(region.top);
    const high = box(870, 144, 140, 104);
    const below = placeScriptBar(
      input({ region, selection: high, avoid: [high] }),
    );
    expect(below.top + BAR.height).toBe(region.bottom);
  });

  it("keeps the side it was on while that side still clears the selection", () => {
    const region = box(880, 97, 388, 200);
    const grown = box(870, 145, 140, 104);
    const below = placeScriptBar(
      input({ region, selection: grown, avoid: [grown], prefer: "below" }),
    );
    expect(below.top + BAR.height).toBe(region.bottom);
    const above = placeScriptBar(
      input({ region, selection: grown, avoid: [grown], prefer: "above" }),
    );
    expect(above.top).toBe(region.top);
  });

  it("docks beside the corner when no edge of the region clears the selection", () => {
    const region = box(880, 97, 388, 200);
    const grown = box(870, 100, 140, 190);
    const at = placeScriptBar(
      input({ region, selection: grown, avoid: [grown] }),
    );
    expect(at.side).toBe("dock");
    expect(meets(barBox(at), CORNER)).toBe(false);
  });

  it("narrows a dock too wide for the row so it stops short of the selection", () => {
    const region = box(729, 97, 427, 200);
    const grown = box(709, 110, 140, 180);
    const at = placeScriptBar(
      input({
        region,
        selection: grown,
        avoid: [grown],
        panel: { width: 852, height: 40 },
        viewport: { left: 0, top: 0, width: 1180, height: 820 },
        corner: box(62, 186, 618, 106),
        avoidStart: 112,
      }),
    );
    expect(at.side).toBe("dock");
    expect(at.left + at.maxWidth).toBeLessThanOrEqual(grown.left);
    expect(at.left).toBeGreaterThanOrEqual(112);
  });

  it("keeps clear of the selection when no corner is drawn and the region is too short", () => {
    const region = box(729, 265, 527, 150);
    const grown = box(729, 309, 92, 92);
    const at = placeScriptBar(
      input({
        region,
        selection: grown,
        avoid: [grown],
        corner: null,
        panel: { width: 660, height: 82 },
        viewport: { left: 0, top: 0, width: 1280, height: 520 },
        avoidStart: 112,
      }),
    );
    expect(at.side).toBe("dock");
    expect(at.left + at.maxWidth).toBeLessThanOrEqual(grown.left);
    expect(at.left).toBeGreaterThanOrEqual(112);
  });

  it("keeps clear of an obstacle such as the hint or the corner controls", () => {
    const region = box(880, 97, 388, 640);
    const sel = box(905, 200, 100, 26);
    const hint = box(890, 230, 300, 70);
    const at = placeScriptBar(
      input({
        region,
        selection: box(905, 200, 300, 100),
        avoid: [sel, hint],
      }),
    );
    expect(meets(barBox(at), hint)).toBe(false);
    expect(meets(barBox(at), sel)).toBe(false);
  });

  it("holds the bar's left edge on the given anchor however wide the selection grows", () => {
    const narrow = placeScriptBar(input({ anchorLeft: 900 }));
    const wide = placeScriptBar(
      input({ anchorLeft: 900, selection: box(905, 191, 328, 52) }),
    );
    expect(narrow.left).toBe(900);
    expect(wide.left).toBe(900);
  });

  it("keeps a stacked dock off the track headers when the bar still fits to their right", () => {
    const at = placeScriptBar(
      input({
        pinned: true,
        panel: { width: 900, height: 40 },
        corner: box(248, 586, 432, 86),
        avoidStart: 111,
      }),
    );
    expect(at.left).toBe(111 + SPACE);
  });

  it("covers the track headers only where the bar cannot fit to their right", () => {
    const at = placeScriptBar(
      input({
        pinned: true,
        panel: { width: 780, height: 40 },
        viewport: { left: 0, top: 0, width: 820, height: 1180 },
        corner: box(178, 509, 440, 106),
        avoidStart: 112,
      }),
    );
    expect(at.left).toBe(SPACE);
  });

  it("docks beside the corner, off the Script header, when the selection scrolled away", () => {
    const at = placeScriptBar(
      input({ pinned: true, selection: box(1005, 97, 57, 0) }),
    );
    expect(at.side).toBe("dock");
    expect(meets(barBox(at), box(880, 49, 388, 48))).toBe(false);
    expect(meets(barBox(at), REGION)).toBe(false);
  });

  it("stacks above the corner when the row beside it is too narrow", () => {
    const at = placeScriptBar(
      input({ pinned: true, corner: box(60, 687, 280, 49) }),
    );
    expect(at.side).toBe("dock");
    expect(at.top + BAR.height).toBeLessThanOrEqual(687 - 8);
    expect(at.left).toBeGreaterThanOrEqual(8);
  });

  it("lines a stacked dock up with the corner's right edge, and keeps it on screen when it is wider than the row", () => {
    const at = placeScriptBar(
      input({
        pinned: true,
        panel: { width: 900, height: 40 },
        corner: box(248, 586, 432, 86),
      }),
    );
    expect(at.side).toBe("dock");
    expect(at.left).toBe(8);
    expect(at.top + BAR.height).toBeLessThanOrEqual(586 - 8);
  });

  it("keeps the whole bar on screen when it is wider than the screen", () => {
    const at = placeScriptBar(
      input({
        panel: { width: 2000, height: 40 },
        viewport: { left: 0, top: 0, width: 820, height: 1180 },
      }),
    );
    expect(at.left).toBe(8);
    expect(at.maxWidth).toBe(804);
  });

  it("rests on the foot of the Script body when no corner is drawn", () => {
    const at = placeScriptBar(input({ pinned: true, corner: null }));
    expect(at.side).toBe("dock");
    expect(at.top + BAR.height).toBe(REGION.bottom - 8);
    expect(at.top).toBeGreaterThanOrEqual(REGION.top + 8);
  });

  it("treats a corner with no box as not drawn", () => {
    const at = placeScriptBar(input({ pinned: true, corner: box(0, 0, 0, 0) }));
    expect(at.top + BAR.height).toBe(REGION.bottom - 8);
  });

  it("never rises above the region when the body is shorter than the bar", () => {
    const at = placeScriptBar(
      input({ pinned: true, corner: null, region: box(880, 97, 388, 30) }),
    );
    expect(at.top).toBeGreaterThanOrEqual(97 + 8);
  });

  const LANDSCAPE = {
    selection: box(128, 295, 66, 42),
    anchorLeft: -90,
    corner: null,
    panel: { width: 436, height: 46 },
    viewport: { left: 0, top: 0, width: 844, height: 390 },
    region: box(12, 295, 820, 42),
    header: box(12, 250, 820, 45),
  };
  const HINT = box(172, 250, 216, 52);
  const GROWN = box(128, 267, 66, 114);

  it("hangs above the Script header when the body is a single line too short for the bar", () => {
    const at = placeScriptBar(input({ ...LANDSCAPE, avoid: [GROWN, HINT] }));
    const bar = box(at.left, at.top, 436, 46);
    expect(meets(bar, LANDSCAPE.selection)).toBe(false);
    expect(meets(bar, LANDSCAPE.header)).toBe(false);
    expect(meets(bar, HINT)).toBe(false);
    expect(meets(bar, GROWN)).toBe(false);
    expect(at.top).toBeGreaterThanOrEqual(8);
    expect(at.left).toBeGreaterThanOrEqual(8);
  });

  it("covers the header, never the selected word, only when nothing above it is free", () => {
    const at = placeScriptBar(
      input({
        ...LANDSCAPE,
        viewport: { left: 0, top: 200, width: 844, height: 190 },
        avoid: [GROWN, HINT],
      }),
    );
    const bar = box(at.left, at.top, 436, 46);
    expect(meets(bar, LANDSCAPE.selection)).toBe(false);
  });

  it("keeps a docked bar on screen when the body runs past the foot of the screen", () => {
    const at = placeScriptBar(
      input({
        pinned: true,
        corner: null,
        panel: { width: 340, height: 90 },
        viewport: { left: 0, top: 0, width: 1024, height: 450 },
        region: box(729, 394, 335, 64),
      }),
    );
    expect(at.top + 90).toBeLessThanOrEqual(450 - 8);
  });

  it("still hangs above the Script header once the word has scrolled up under it", () => {
    const grown = box(128, 227, 66, 154);
    const at = placeScriptBar(input({ ...LANDSCAPE, avoid: [grown, HINT] }));
    const bar = box(at.left, at.top, 436, 46);
    expect(meets(bar, LANDSCAPE.header)).toBe(false);
    expect(meets(bar, LANDSCAPE.selection)).toBe(false);
    expect(meets(bar, HINT)).toBe(false);
  });

  it("never rises above the stage band, whatever the Script header height", () => {
    const at = placeScriptBar(
      input({
        ...LANDSCAPE,
        header: box(729, 209, 427, 185),
        selection: box(753, 395, 44, 26),
        region: box(729, 394, 427, 101),
        panel: { width: 564, height: 90 },
        viewport: { left: 0, top: 193, width: 1180, height: 418 },
        avoid: [box(753, 340, 44, 140)],
      }),
    );
    expect(at.top).toBeGreaterThanOrEqual(193);
  });

  it("caps a pinned wide Show selection bar short of FindBar's Replace row at 200% text", () => {
    const headerAndFind = box(880, 96, 400, 320);
    const findBar = box(880, 176, 400, 240);
    const wordBox = box(905, 500, 120, 52);
    const at = placeScriptBar(
      input({
        pinned: true,
        selection: wordBox,
        header: headerAndFind,
        region: box(880, 416, 400, 260),
        panel: { width: 700, height: 90 },
        viewport: { left: 0, top: 80, width: 1280, height: 620 },
        corner: box(420, 480, 440, 96),
        avoidStart: 240,
        avoid: [wordBox, findBar],
      }),
    );
    const placedWidth = Math.min(700, at.maxWidth);
    const bar = box(at.left, at.top, placedWidth, 90);
    expect(meets(bar, findBar)).toBe(false);
    expect(meets(bar, headerAndFind)).toBe(false);
  });

  it("caps a pinned wide bar short of the Script pane even when the scrolled word leaves stacked empty", () => {
    const pad = SPACE * 2;
    const scrolledOff = box(709, 158, 132, 228);
    const region = box(729, 298, 427, 394);
    const at = placeScriptBar(
      input({
        pinned: true,
        selection: scrolledOff,
        header: box(729, 209, 427, 89),
        region,
        panel: { width: 1068, height: 90 },
        viewport: { left: 0, top: 0, width: 1180, height: 820 },
        corner: box(140, 638, 540, 62),
        avoidStart: 200,
        margin: pad,
        gap: pad,
        avoid: [scrolledOff],
      }),
    );
    expect(at.side).toBe("dock");
    expect(at.left).toBe(216);
    expect(at.left + at.maxWidth).toBeLessThanOrEqual(region.left - pad);
  });
});

describe("placeClearOfExclusion", () => {
  const GAP_PX = 16;
  const viewport = { left: 200, top: 80, width: 1080, height: 620 };
  const within = { left: 0, top: 80, right: 1280, bottom: 700 };
  const findBox = box(720, 255, 560, 295);
  const corner = box(230, 580, 445, 70);
  const anchor = box(220, 280, 320, 120);

  it("leaves natural placement unconstrained when it already clears the FindBar", () => {
    const result = placeClearOfExclusion({
      anchor,
      panel: { width: 420, height: 80 },
      naturalWidth: 420,
      viewport,
      excluded: [findBox, corner],
      avoidBox: findBox,
      within,
      margin: GAP_PX,
      gap: GAP_PX,
      clearTop: 180,
    });
    expect(result.avail).toBeNull();
    expect(result.placed.left + 420).toBeLessThanOrEqual(findBox.left);
  });

  it("keeps the floating ActionBar default prefer='above' when room exists above the anchor", () => {
    const tallAnchor = box(220, 340, 260, 120);
    const result = placeClearOfExclusion({
      anchor: tallAnchor,
      panel: { width: 320, height: 80 },
      naturalWidth: 320,
      viewport,
      excluded: [findBox, corner],
      avoidBox: findBox,
      within,
      margin: GAP_PX,
      gap: GAP_PX,
      clearTop: 180,
    });
    expect(result.avail).toBeNull();
    expect(result.placed.side).toBe("above");
    expect(result.placed.top + 80).toBeLessThanOrEqual(tallAnchor.top - GAP_PX);
  });

  it("caps avail and shifts left of FindBar when a wide Show selection bar would cross Replace", () => {
    const first = placeClearOfExclusion({
      anchor,
      panel: { width: 920, height: 90 },
      naturalWidth: 920,
      viewport,
      excluded: [findBox, corner],
      avoidBox: findBox,
      within,
      margin: GAP_PX,
      gap: GAP_PX,
      clearTop: 180,
    });
    expect(first.avail).toBe(488);
    expect(first.placed.maxWidth).toBeLessThanOrEqual(488);
    expect(first.placed.left + first.placed.maxWidth).toBeLessThanOrEqual(
      findBox.left,
    );

    const folded = placeClearOfExclusion({
      anchor,
      panel: { width: 320, height: 90 },
      naturalWidth: 920,
      viewport,
      excluded: [findBox, corner],
      avoidBox: findBox,
      within,
      margin: GAP_PX,
      gap: GAP_PX,
      clearTop: 180,
    });
    expect(folded.avail).toBe(488);
    expect(folded.placed.left + 320).toBeLessThanOrEqual(findBox.left);
  });
});

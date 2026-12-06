import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { at, first } from "../../test/at";
import {
  CHOOSER_CAPTION_HALF_PX,
  CHOOSER_CHIP_PX,
  CHOOSER_EDGE_PX,
  CHOOSER_GAP_PX,
  CHOOSER_MAX_CHIPS,
  CHOOSER_RISE_PX,
  CHOOSER_ROOM_PX,
  CHOOSER_SAG_PX,
  chooserChipPx,
  chooserPageSizes,
  layoutChips,
} from "./chooserMath";

const bounds = { left: 0, top: 0, right: 320, bottom: 600 };
const finger = { x: 160, y: 300 };
const HALF_CHIP = CHOOSER_CHIP_PX / 2;

describe("the chooser's numbers", () => {
  it("are the chooser's numbers: spec-edit POP-CHOOSER gives 44 px and 56 px; the 8 px gap, 16 px edge and five-chip cap are the chooser's own", () => {
    expect(CHOOSER_CHIP_PX).toBe(44);
    expect(CHOOSER_RISE_PX).toBe(56);
    expect(CHOOSER_GAP_PX).toBe(8);
    expect(CHOOSER_EDGE_PX).toBe(16);
    expect(CHOOSER_MAX_CHIPS).toBe(5);
    expect(CHOOSER_SAG_PX).toBe(6);
    expect(CHOOSER_ROOM_PX).toBe(48);
    expect(CHOOSER_CAPTION_HALF_PX).toBe(120);
  });

  it("do not import the legacy timeline layout", () => {
    const source = readFileSync(
      join(dirname(fileURLToPath(import.meta.url)), "chooserMath.ts"),
      "utf8",
    );
    expect(source).not.toMatch(/from "\.\.\/\.\.\/timeline/);
  });
});

describe("layoutChips", () => {
  it("fans three chips on the arc: the middle one 56 px above the point, the outer ones sagged to 50", () => {
    const { placement, centers } = layoutChips(3, finger, bounds);
    expect(placement).toBe("above");
    expect(centers).toEqual([
      { x: 108, y: 250 },
      { x: 160, y: 244 },
      { x: 212, y: 250 },
    ]);
  });

  it("puts two chips 52 px apart, centred on the point", () => {
    const { centers } = layoutChips(2, finger, bounds);
    expect(centers.map((c) => c.x)).toEqual([134, 186]);
    expect(first(centers).y).toBe(250);
    expect(at(centers, 1).y).toBe(250);
  });

  it("keeps every chip's lower edge at least 28 px above the point, exactly 28 for the outermost of 2 to 5", () => {
    for (const count of [2, 3, 4, 5]) {
      const { centers } = layoutChips(count, finger, bounds);
      for (const c of centers) {
        expect(finger.y - (c.y + HALF_CHIP)).toBeGreaterThanOrEqual(28);
      }
      const lowest = Math.max(...centers.map((c) => c.y));
      expect(finger.y - (lowest + HALF_CHIP)).toBeCloseTo(28, 10);
    }
    const middle = at(layoutChips(3, finger, bounds).centers, 1);
    expect(finger.y - (middle.y + HALF_CHIP)).toBe(34);
  });

  it("keeps the clearance wherever the point is", () => {
    for (const x of [5, 80, 160, 240, 315]) {
      for (const count of [2, 3, 4, 5]) {
        const { placement, centers } = layoutChips(
          count,
          { x, y: 300 },
          bounds,
        );
        expect(placement).toBe("above");
        for (const c of centers) {
          expect(300 - (c.y + HALF_CHIP)).toBeGreaterThanOrEqual(28 - 1e-9);
        }
      }
    }
  });

  it("draws at most five chips", () => {
    expect(layoutChips(8, finger, bounds).centers).toHaveLength(5);
  });

  it("clamps the fan 16 px inside the box at a side edge", () => {
    const left = layoutChips(3, { x: 5, y: 300 }, bounds).centers;
    expect(first(left).x - HALF_CHIP).toBe(16);
    expect(left.map((c) => c.x)).toEqual([38, 90, 142]);
    const right = layoutChips(3, { x: 318, y: 300 }, bounds).centers;
    expect(at(right, 2).x + HALF_CHIP).toBe(320 - 16);
  });

  it("opens below the point when the room above cannot hold the rise, the chip and the caption", () => {
    const need = CHOOSER_RISE_PX + HALF_CHIP + CHOOSER_ROOM_PX;
    expect(need).toBe(126);
    const edge = bounds.top + CHOOSER_EDGE_PX + need;
    expect(layoutChips(3, { x: 160, y: edge }, bounds).placement).toBe("above");
    const below = layoutChips(3, { x: 160, y: edge - 1 }, bounds);
    expect(below.placement).toBe("below");
    expect(at(below.centers, 1).y).toBe(edge - 1 + 56);
    expect(first(below.centers).y).toBe(edge - 1 + 56 - 6);
  });

  it("takes the roomier side when neither holds the fan", () => {
    const short = { left: 0, top: 0, right: 320, bottom: 200 };
    expect(layoutChips(3, { x: 160, y: 120 }, short).placement).toBe("above");
    expect(layoutChips(3, { x: 160, y: 60 }, short).placement).toBe("below");
  });

  it("puts the caption 8 px beyond the arc, on the far side from the point", () => {
    const above = layoutChips(3, finger, bounds);
    expect(above.caption).toEqual({ x: 160, y: 244 - 22 - 8 });
    const below = layoutChips(3, { x: 160, y: 60 }, bounds);
    expect(below.caption).toEqual({ x: 160, y: 60 + 56 + 22 + 8 });
  });

  it("keeps the caption's 240 px width inside the box's 16 px gutters", () => {
    const left = layoutChips(2, { x: 10, y: 300 }, bounds);
    expect(left.caption.x).toBe(120 + 16);
    const right = layoutChips(2, { x: 315, y: 300 }, bounds);
    expect(right.caption.x).toBe(320 - 120 - 16);
  });
});

describe("chooserChipPx", () => {
  it("keeps the touch minimum for three or four chips at 393 px and shrinks five toward 44 px in a narrow box", () => {
    expect([5, 4, 3].map((n) => chooserChipPx(n, 320, 66))).toEqual([
      50, 63, 66,
    ]);
    expect(chooserChipPx(3, 393, 66)).toBe(66);
    expect(chooserChipPx(4, 393, 66)).toBe(66);
    expect(chooserChipPx(5, 393, 66)).toBe(63);
  });

  it("is 44 px at the 16 px root in every box from 284 px up", () => {
    for (let width = 284; width <= 1200; width += 7) {
      expect(chooserChipPx(5, width, 44)).toBe(44);
    }
  });

  it("follows the width fit when the touch minimum is larger: the fit alone is 44 from 284 to 289 px and 45 at 290 px", () => {
    expect(chooserChipPx(5, 284, 66)).toBe(44);
    expect(chooserChipPx(5, 289, 66)).toBe(44);
    expect(chooserChipPx(5, 290, 66)).toBe(45);
    expect(chooserChipPx(5, 250, 66)).toBe(44);
  });

  it("never goes under 44 px", () => {
    expect(chooserChipPx(5, 200, 66)).toBe(44);
  });
});

describe("layoutChips at a larger chip and root", () => {
  const sizes = [
    { chip: 44, rem: 16 },
    { chip: 66, rem: 24 },
  ];
  const xs = [4, 20, 60, 160, 260, 316];

  it("keeps neighbours at least a scaled 8 px apart, the outer chips 28 px clear, and everything inside the gutters", () => {
    for (const { chip: touchMin, rem } of sizes) {
      for (let count = 2; count <= 5; count++) {
        const chip = chooserChipPx(count, 393, touchMin);
        const scale = chip / 44;
        for (const x of xs) {
          const box = { left: 0, top: 0, right: 393, bottom: 600 };
          const origin = { x, y: 300 };
          const { centers, caption, captionMax } = layoutChips(
            count,
            origin,
            box,
            {
              chip,
              rem,
            },
          );
          for (let i = 1; i < centers.length; i++) {
            const dx = at(centers, i).x - at(centers, i - 1).x;
            const dy = at(centers, i).y - at(centers, i - 1).y;
            expect(Math.hypot(dx, dy)).toBeGreaterThanOrEqual(
              chip + 8 * scale - 0.001,
            );
          }
          const outer = Math.max(
            ...centers.map((c) => Math.abs(c.y - origin.y)),
          );
          const lowest = Math.min(
            ...centers.map((c) => Math.abs(c.y - origin.y) - chip / 2),
          );
          expect(lowest).toBeGreaterThanOrEqual(28 - 0.001);
          expect(outer).toBeGreaterThan(0);
          for (const c of centers) {
            expect(c.x - chip / 2).toBeGreaterThanOrEqual(16 - 0.001);
            expect(c.x + chip / 2).toBeLessThanOrEqual(393 - 16 + 0.001);
          }
          expect(caption.x - captionMax / 2).toBeGreaterThanOrEqual(16 - 0.001);
          expect(caption.x + captionMax / 2).toBeLessThanOrEqual(
            393 - 16 + 0.001,
          );
        }
      }
    }
  });

  it("puts the outermost chip's lower edge exactly 28 px from the point at chip 66", () => {
    const { centers } = layoutChips(
      3,
      { x: 196, y: 300 },
      { left: 0, top: 0, right: 393, bottom: 600 },
      { chip: 66, rem: 24 },
    );
    expect(300 - first(centers).y - 33).toBeCloseTo(28, 5);
    expect(300 - at(centers, 1).y).toBeCloseTo(70, 5);
    expect(at(centers, 1).x - first(centers).x).toBe(78);
  });

  it("needs the scaled rise, half a chip and the caption room before it opens above", () => {
    const box = { left: 0, top: 0, right: 393, bottom: 600 };
    const need = 70 + 33 + 48 * 1.5;
    const big = { chip: 66, rem: 24 };
    expect(layoutChips(3, { x: 196, y: 16 + need }, box, big).placement).toBe(
      "above",
    );
    expect(
      layoutChips(3, { x: 196, y: 16 + need - 1 }, box, big).placement,
    ).toBe("below");
  });

  it("caps the caption at 15 rem (360 px at 24 px) in a wide box and at the box minus gutters in a narrow one", () => {
    const big = { chip: 50, rem: 24 };
    const wide = layoutChips(
      3,
      { x: 300, y: 300 },
      { left: 0, top: 0, right: 600, bottom: 600 },
      big,
    );
    expect(wide.captionMax).toBe(360);
    const narrow = layoutChips(
      5,
      { x: 160, y: 300 },
      { left: 0, top: 0, right: 320, bottom: 600 },
      big,
    );
    expect(narrow.captionMax).toBe(288);
    expect(narrow.caption.x).toBe(160);
    const tiny = layoutChips(
      2,
      { x: 130, y: 300 },
      { left: 0, top: 0, right: 260, bottom: 600 },
    );
    expect(tiny.captionMax).toBe(228);
  });
});

describe("chooserChipPx in a short box", () => {
  it("shrinks the chip so the fan and its caption fit the roomier side, never under 44 px", () => {
    const rem = 24;
    expect(chooserChipPx(3, 393, 66, { room: 164, rem })).toBe(56);
    expect(chooserChipPx(3, 393, 66, { room: 100, rem })).toBe(44);
    expect(chooserChipPx(3, 393, 66, { room: 1000, rem })).toBe(66);
  });

  it("changes nothing at the 16 px root in a box tall enough", () => {
    expect(chooserChipPx(5, 400, 44, { room: 176, rem: 16 })).toBe(44);
    expect(chooserChipPx(5, 400, 66, { room: 176, rem: 16 })).toBe(
      chooserChipPx(5, 400, 66),
    );
  });

  it("keeps the fan and caption inside a box that a smaller chip can fit", () => {
    const rem = 24;
    const box = { left: 0, top: 0, right: 393, bottom: 260 };
    const at = { x: 196, y: 180 };
    const room = Math.max(at.y - 16, 260 - 16 - at.y);
    const chip = chooserChipPx(3, 393, 66, { room, rem });
    const { centers, caption, placement } = layoutChips(3, at, box, {
      chip,
      rem,
    });
    expect(placement).toBe("above");
    const top = Math.min(...centers.map((c) => c.y)) - chip / 2;
    expect(top).toBeGreaterThanOrEqual(16 + 48 * 1.5 - 0.001);
    expect(caption.y).toBeLessThan(top);
  });
});

it("partitions every target into pages that fit their navigation controls", () => {
  expect(chooserPageSizes(0)).toEqual([0]);
  expect(chooserPageSizes(1)).toEqual([1]);
  for (let total = 2; total <= 100; total++) {
    const sizes = chooserPageSizes(total);
    expect(sizes.reduce((a, b) => a + b, 0)).toBe(total);
    expect(
      sizes.every(
        (size, page) =>
          size + (page > 0 ? 1 : 0) + (page < sizes.length - 1 ? 1 : 0) <=
          CHOOSER_MAX_CHIPS,
      ),
    ).toBe(true);
    for (const size of sizes) expect(size).toBeGreaterThan(0);
    if (total <= 5) expect(sizes).toEqual([total]);
  }
  expect(chooserPageSizes(12)).toEqual([4, 3, 3, 2]);
});

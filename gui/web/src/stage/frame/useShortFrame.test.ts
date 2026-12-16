import { describe, expect, it } from "vitest";
import {
  deliverListFloor,
  type FrameFitSizes,
  frameFolds,
  prepareListFloor,
  reserveEditRows,
} from "./useShortFrame";

const fits: FrameFitSizes = {
  frameHeight: 700,
  headerHeight: 60,
  playerHeight: 80,
  tabsHeight: 56,
  rowsHeight: 0,
  lanesMin: 200,
  bodyMin: 0,
  laneAreaHeight: 0,
  cornerHeight: 0,
};

describe("frameFolds", () => {
  it("keeps a frame that holds the header, Player, tab bar and lanes", () => {
    expect(frameFolds(fits)).toBe(false);
    expect(frameFolds({ ...fits, frameHeight: 396 })).toBe(false);
  });

  it("folds one pixel below the total", () => {
    expect(frameFolds({ ...fits, frameHeight: 395 })).toBe(true);
  });

  it("counts the Edit rows a fold takes away", () => {
    expect(frameFolds({ ...fits, frameHeight: 396, rowsHeight: 47 })).toBe(
      true,
    );
    expect(frameFolds({ ...fits, frameHeight: 443, rowsHeight: 47 })).toBe(
      false,
    );
  });

  it("folds sooner as the header wraps taller", () => {
    expect(frameFolds({ ...fits, frameHeight: 450 })).toBe(false);
    expect(frameFolds({ ...fits, frameHeight: 450, headerHeight: 150 })).toBe(
      true,
    );
  });

  it("folds when the grown Player takes more than 40% of a tall frame", () => {
    const tall = { ...fits, frameHeight: 844, headerHeight: 60 };
    expect(frameFolds({ ...tall, playerHeight: 337 })).toBe(false);
    expect(frameFolds({ ...tall, playerHeight: 338 })).toBe(true);
    expect(frameFolds({ ...tall, playerHeight: 410 })).toBe(true);
  });

  it("folds when the corner would leave the lanes less than their floor", () => {
    const edit = { ...fits, laneAreaHeight: 254, cornerHeight: 54 };
    expect(frameFolds(edit)).toBe(false);
    expect(frameFolds({ ...edit, cornerHeight: 55 })).toBe(true);
    expect(frameFolds({ ...edit, laneAreaHeight: 253 })).toBe(true);
  });

  it("folds the 844x390 Edit frame, whose lane area is exactly the lanes' floor", () => {
    const edit = {
      ...fits,
      frameHeight: 390,
      headerHeight: 49,
      playerHeight: 56,
      tabsHeight: 0,
      lanesMin: 192,
      bodyMin: 0,
      laneAreaHeight: 192,
      cornerHeight: 54,
    };
    expect(frameFolds(edit)).toBe(true);
    expect(frameFolds({ ...edit, cornerHeight: 0 })).toBe(false);
  });

  it("never folds on a size that did not measure", () => {
    expect(frameFolds({ ...fits, frameHeight: 0 })).toBe(false);
    expect(frameFolds({ ...fits, lanesMin: Number.NaN })).toBe(false);
  });
});

describe("frameFolds with a Prepare list floor", () => {
  const rem = (px: number) => 22 * px;
  const phone = (root: number, header: number, bar: number): FrameFitSizes => ({
    frameHeight: 844,
    headerHeight: header,
    playerHeight: bar,
    tabsHeight: bar,
    rowsHeight: 0,
    lanesMin: 0,
    bodyMin: rem(root),
    laneAreaHeight: 0,
    cornerHeight: 0,
  });

  it("keeps the 390 x 844 phone whole at 100% and 150% text", () => {
    expect(frameFolds(phone(16, 45, 56))).toBe(false);
    expect(frameFolds(phone(24, 139, 84))).toBe(false);
  });

  it("folds it at 175% and 200% text", () => {
    expect(frameFolds(phone(28, 162, 98))).toBe(true);
    expect(frameFolds(phone(32, 185, 112))).toBe(true);
  });

  it("folds one pixel below the chrome plus the floor", () => {
    const sizes = phone(16, 45, 56);
    const total = 45 + 56 + 56 + sizes.bodyMin;
    expect(frameFolds({ ...sizes, frameHeight: total })).toBe(false);
    expect(frameFolds({ ...sizes, frameHeight: total - 1 })).toBe(true);
  });

  it("is the larger of the lanes' floor and the list floor, not their sum", () => {
    expect(frameFolds({ ...fits, frameHeight: 396, bodyMin: 100 })).toBe(false);
    expect(frameFolds({ ...fits, frameHeight: 395, bodyMin: 100 })).toBe(true);
    expect(frameFolds({ ...fits, frameHeight: 395, bodyMin: 300 })).toBe(true);
    expect(frameFolds({ ...fits, frameHeight: 496, bodyMin: 300 })).toBe(false);
    expect(frameFolds({ ...fits, frameHeight: 495, bodyMin: 300 })).toBe(true);
  });

  it("changes nothing when the stage has no list floor", () => {
    expect(frameFolds({ ...phone(32, 185, 112), bodyMin: 0 })).toBe(false);
  });

  it("never folds on a floor that did not measure", () => {
    expect(frameFolds({ ...phone(32, 185, 112), bodyMin: Number.NaN })).toBe(
      false,
    );
  });
});

describe("frameFolds on a frame with no Player", () => {
  it("fits a Record-like frame whose tab bar is measured at its natural height", () => {
    const record = {
      frameHeight: 844,
      headerHeight: 45,
      playerHeight: 0,
      tabsHeight: 56,
      rowsHeight: 0,
      lanesMin: 192,
      bodyMin: 0,
      laneAreaHeight: 0,
      cornerHeight: 0,
    };
    expect(frameFolds(record)).toBe(false);
    expect(frameFolds({ ...record, tabsHeight: 682 })).toBe(true);
  });
});

describe("reserveEditRows", () => {
  const unmounted = (frameHeight: number): FrameFitSizes => ({
    frameHeight,
    headerHeight: 45,
    playerHeight: 56,
    tabsHeight: 56,
    rowsHeight: 0,
    lanesMin: 192,
    bodyMin: 0,
    laneAreaHeight: 0,
    cornerHeight: 0,
  });
  const small = { rowsHeight: 175, cornerHeight: 102, lanes: true };
  const tall = { rowsHeight: 64, cornerHeight: 54, lanes: true };

  it("folds the 320 x 568 Edit frame before its rows have mounted", () => {
    expect(frameFolds(unmounted(568))).toBe(false);
    expect(frameFolds(reserveEditRows(unmounted(568), small))).toBe(true);
  });

  it("keeps the 390 x 844 Edit frame whole before its rows have mounted", () => {
    expect(frameFolds(reserveEditRows(unmounted(844), tall))).toBe(false);
  });

  it("gives the lanes what the rows and the other regions leave", () => {
    const sizes = reserveEditRows(unmounted(568), small);
    expect(sizes.rowsHeight).toBe(175);
    expect(sizes.laneAreaHeight).toBe(568 - 45 - 56 - 56 - 175);
    expect(sizes.cornerHeight).toBe(102);
  });

  it("reserves the rows alone on the Script surface, which has no lanes", () => {
    const sizes = reserveEditRows(unmounted(568), { ...small, lanes: false });
    expect(sizes.rowsHeight).toBe(175);
    expect(sizes.laneAreaHeight).toBe(0);
    expect(sizes.cornerHeight).toBe(0);
  });

  it("is the same fold as the measured rows give", () => {
    const measured: FrameFitSizes = {
      ...unmounted(568),
      rowsHeight: 175,
      laneAreaHeight: 568 - 45 - 56 - 56 - 175,
      cornerHeight: 102,
    };
    expect(reserveEditRows(unmounted(568), small)).toEqual(measured);
  });
});

describe("prepareListFloor", () => {
  const portrait = { width: 390, height: 844 };

  it("is the token on Prepare in a portrait frame", () => {
    expect(prepareListFloor("prepare", portrait, 704)).toBe(704);
  });

  it("is nothing on any other stage", () => {
    for (const stage of ["record", "edit", "review", "deliver"]) {
      expect(prepareListFloor(stage, portrait, 704)).toBe(0);
    }
  });

  it("is nothing in a landscape or square frame", () => {
    expect(prepareListFloor("prepare", { width: 844, height: 390 }, 352)).toBe(
      0,
    );
    expect(prepareListFloor("prepare", { width: 500, height: 500 }, 352)).toBe(
      0,
    );
  });

  it("is nothing when the token did not resolve", () => {
    expect(prepareListFloor("prepare", portrait, 0)).toBe(0);
    expect(prepareListFloor("prepare", portrait, Number.NaN)).toBe(0);
    expect(prepareListFloor("prepare", portrait, -1)).toBe(0);
  });
});

describe("deliverListFloor", () => {
  it("is the token on Deliver regardless of orientation", () => {
    expect(deliverListFloor("deliver", 320)).toBe(320);
    expect(deliverListFloor("deliver", 640)).toBe(640);
  });

  it("is nothing off Deliver or when invalid", () => {
    for (const stage of ["record", "prepare", "edit", "review"]) {
      expect(deliverListFloor(stage, 320)).toBe(0);
    }
    expect(deliverListFloor("deliver", 0)).toBe(0);
    expect(deliverListFloor("deliver", Number.NaN)).toBe(0);
    expect(deliverListFloor("deliver", -1)).toBe(0);
  });
});

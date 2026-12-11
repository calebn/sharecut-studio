import { describe, expect, it } from "vitest";
import {
  bandHeight,
  DOCK_BAND_HYSTERESIS_REM,
  DOCK_BAND_REM,
  DOCK_MAX_PX,
  DOCK_MIN_PX,
  dockBlock,
  scriptBarForm,
  stageMargin,
} from "./scriptBarForm";

const REM = 16;
const NEED = DOCK_BAND_REM * REM;
const MARGIN = DOCK_BAND_HYSTERESIS_REM * REM;
const ONE_PX = 1;

describe("scriptBarForm", () => {
  it("floats while the band holds the bar and docks below that", () => {
    expect(scriptBarForm({ band: NEED, rem: REM, was: "floating" })).toBe(
      "floating",
    );
    expect(
      scriptBarForm({ band: NEED - ONE_PX, rem: REM, was: "floating" }),
    ).toBe("dock");
  });

  it("keeps the dock until the band clears the hysteresis", () => {
    expect(scriptBarForm({ band: NEED, rem: REM, was: "dock" })).toBe("dock");
    expect(
      scriptBarForm({ band: NEED + MARGIN - ONE_PX, rem: REM, was: "dock" }),
    ).toBe("dock");
    expect(scriptBarForm({ band: NEED + MARGIN, rem: REM, was: "dock" })).toBe(
      "floating",
    );
  });

  it("scales the need with the text size and uses 12 rem in short frames", () => {
    expect(scriptBarForm({ band: 150, rem: REM, was: "floating" })).toBe(
      "floating",
    );
    expect(scriptBarForm({ band: 150, rem: 2 * REM, was: "floating" })).toBe(
      "dock",
    );
    // 1280x640 at 200% text is not data-frame-short (~335px band) and stays floating.
    expect(scriptBarForm({ band: 335, rem: 2 * REM, was: "floating" })).toBe(
      "floating",
    );
    // 800x300..800x460 at 200% text in data-frame-short gives band 210..370px -> dock.
    expect(
      scriptBarForm({
        band: 370,
        rem: 2 * REM,
        was: "floating",
        shortFrame: true,
      }),
    ).toBe("dock");
    // 844x390 at 100% text in data-frame-short gives band ~300px -> floating.
    expect(
      scriptBarForm({
        band: 300,
        rem: REM,
        was: "floating",
        shortFrame: true,
      }),
    ).toBe("floating");
  });

  it("measures the band between the header and the Player", () => {
    expect(bandHeight({ above: 193, below: 301 })).toBe(108);
    expect(bandHeight({ above: 300, below: 100 })).toBe(0);
  });

  it("holds the dock to a touch row, however short the band", () => {
    expect(dockBlock(128)).toBe(DOCK_MAX_PX);
    expect(dockBlock(48)).toBe(DOCK_MAX_PX);
    expect(dockBlock(20)).toBe(DOCK_MIN_PX);
    expect(dockBlock(0)).toBe(DOCK_MIN_PX);
  });

  it("reserves the dock's height but leaves the stage body a floor", () => {
    expect(stageMargin(300, 48)).toBe(48);
    expect(stageMargin(78, 48)).toBe(48);
    expect(stageMargin(58, 48)).toBe(42);
    expect(stageMargin(18, 48)).toBe(2);
    expect(stageMargin(0, 48)).toBe(0);
  });
});

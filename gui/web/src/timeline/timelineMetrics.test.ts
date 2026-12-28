import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import {
  LANE_HEIGHT,
  MARKER_ROW_HEIGHT,
  MAX_FIT_LANE_HEIGHT,
  RULER_HEIGHT,
} from "../utils/layout";
import {
  fitLaneHeight,
  markerLaneHeight,
  markerRows,
  resolveLaneHeight,
  shortTouchFit,
  shortTouchFloorPx,
  shrunkShortLane,
  useGestureStable,
} from "./timelineMetrics";

describe("useGestureStable", () => {
  function setup() {
    return renderHook(({ live }) => useGestureStable(live), {
      initialProps: { live: { laneHeight: 150 } },
    });
  }

  it("follows live values when nothing holds", () => {
    const { result, rerender } = setup();
    rerender({ live: { laneHeight: 120 } });
    expect(result.current.value).toEqual({ laneHeight: 120 });
  });

  it("freezes while held and catches up on release", () => {
    const { result, rerender } = setup();
    let release: (() => void) | undefined;
    act(() => {
      release = result.current.hold();
    });
    // A collaborator's update re-fits the lanes mid-drag.
    rerender({ live: { laneHeight: 96 } });
    expect(result.current.value).toEqual({ laneHeight: 150 });
    act(() => release?.());
    expect(result.current.value).toEqual({ laneHeight: 96 });
  });

  it("stays frozen until every hold is released, once each", () => {
    const { result, rerender } = setup();
    let first: (() => void) | undefined;
    let second: (() => void) | undefined;
    act(() => {
      first = result.current.hold();
      second = result.current.hold();
    });
    rerender({ live: { laneHeight: 96 } });
    act(() => {
      first?.();
      first?.();
    });
    expect(result.current.value).toEqual({ laneHeight: 150 });
    act(() => second?.());
    expect(result.current.value).toEqual({ laneHeight: 96 });
  });
});

describe("fitLaneHeight", () => {
  it("grows lanes to fill the stage when few tracks fit", () => {
    expect(fitLaneHeight(400, 2)).toBe(200);
  });

  it("caps tall lanes and keeps the default floor", () => {
    expect(fitLaneHeight(2000, 2)).toBe(MAX_FIT_LANE_HEIGHT);
    expect(fitLaneHeight(300, 10)).toBe(LANE_HEIGHT);
  });

  it("falls back to the default before the stage is measured", () => {
    expect(fitLaneHeight(0, 2)).toBe(LANE_HEIGHT);
    expect(fitLaneHeight(-40, 2)).toBe(LANE_HEIGHT);
    expect(fitLaneHeight(500, 0)).toBe(LANE_HEIGHT);
  });
});

describe("resolveLaneHeight", () => {
  it.each(["fixed", "fit"] as const)(
    "preserves independent phone touch targets in %s mode",
    (mode) => {
      expect(
        resolveLaneHeight({
          mode,
          fixedPx: 72,
          availablePx: 300,
          trackCount: 10,
          fit: { kind: "touch" },
        }),
      ).toBe(104);
    },
  );

  it("ignores stage size and track count in fixed mode", () => {
    const fixed = (fixedPx: number) =>
      resolveLaneHeight({
        fit: { kind: "pointer" },
        mode: "fixed",
        fixedPx,
        availablePx: 400,
        trackCount: 2,
      });
    expect(fixed(104)).toBe(104);
    expect(fixed(500)).toBe(240);
    expect(fixed(10)).toBe(72);
  });

  it("delegates to fitLaneHeight in fit mode", () => {
    expect(
      resolveLaneHeight({
        fit: { kind: "pointer" },
        mode: "fit",
        fixedPx: 104,
        availablePx: 400,
        trackCount: 2,
      }),
    ).toBe(200);
    expect(
      resolveLaneHeight({
        fit: { kind: "pointer" },
        mode: "fit",
        fixedPx: 104,
        availablePx: 300,
        trackCount: 10,
      }),
    ).toBe(LANE_HEIGHT);
  });

  describe("on a short touch screen (#1077)", () => {
    const short = (input: {
      mode?: "fixed" | "fit";
      fixedPx?: number;
      floorPx?: number;
      availablePx?: number;
    }) =>
      resolveLaneHeight({
        mode: input.mode ?? "fixed",
        fixedPx: input.fixedPx ?? 104,
        availablePx: input.availablePx ?? 205,
        trackCount: 2,
        fit: { kind: "touchShort", floorPx: input.floorPx ?? 72, minPx: 64 },
      });

    it("drops a fixed height to the compact lane, whatever the stage", () => {
      expect(short({})).toBe(72);
      expect(short({ fixedPx: 192, availablePx: 600 })).toBe(72);
    });

    it("still fills the stage in fit mode", () => {
      expect(short({ mode: "fit", availablePx: 300 })).toBe(150);
      expect(short({ mode: "fit", availablePx: 100 })).toBe(72);
    });

    it("keeps large-text identity chips whole", () => {
      expect(shortTouchFloorPx(16)).toBe(72);
      expect(shortTouchFloorPx(32)).toBe(104);
      expect(short({ floorPx: shortTouchFloorPx(32) })).toBe(104);
    });
  });
});

describe("shrunkShortLane", () => {
  const fit = (
    spacePx: number,
    trackCount = 2,
    floorPx = 72,
    minPx = 64,
    scriptPx = 68,
  ) =>
    shrunkShortLane({
      spacePx,
      scriptPx,
      headerSparePx: 4,
      trackCount,
      floorPx,
      minPx,
    });

  it("keeps the floor while every track is whole at it", () => {
    expect(fit(144)).toBeNull();
  });

  it("yields the Script when floor lanes that cannot shrink fit only without it", () => {
    expect(fit(280, 2, 104, 104, 150)).toEqual({
      lanePx: 104,
      headerTrimPx: 0,
    });
    expect(fit(358, 2, 104, 104, 150)).toBeNull();
    expect(fit(207, 2, 104, 104, 150)).toBeNull();
    expect(fit(280, 1, 104, 104, 250)).toBeNull();
    expect(fit(150)).toBeNull();
  });

  it("shrinks without the header when the space allows", () => {
    expect(fit(130)).toEqual({ lanePx: 65, headerTrimPx: 0 });
  });

  it("trims the header when only that makes every track whole", () => {
    expect(fit(127)).toEqual({ lanePx: 65, headerTrimPx: 4 });
    expect(fit(124)).toEqual({ lanePx: 64, headerTrimPx: 4 });
  });

  it("keeps the floor when a track would still be cut", () => {
    expect(fit(123)).toBeNull();
    expect(fit(127, 3)).toBeNull();
  });

  it("leaves one track at the floor", () => {
    expect(fit(66, 1)).toBeNull();
  });

  it("never undercuts a floor that large text raised", () => {
    expect(fit(150, 2, 78, 78)).toBeNull();
  });

  it("never undercuts the identity chip and its meter at large text", () => {
    const { floorPx, minPx } = shortTouchFit(20);
    expect([floorPx, minPx]).toEqual([72, 65]);
    expect(fit(130, 2, floorPx, minPx)).toEqual({
      lanePx: 65,
      headerTrimPx: 0,
    });
    expect(fit(126, 2, floorPx, minPx)).toEqual({
      lanePx: 65,
      headerTrimPx: 4,
    });
    expect(fit(125, 2, floorPx, minPx)).toBeNull();
    expect(shortTouchFit(16).minPx).toBe(64);
  });
});

describe("marker rows", () => {
  const base = {
    chapters: [],
    socialClips: [],
    comments: [],
  };

  it("collapses to one quiet row when nothing is marked", () => {
    const rows = markerRows(base);
    expect(rows).toEqual({
      chapters: false,
      social: false,
      comments: false,
      clipping: false,
    });
    expect(markerLaneHeight(rows)).toBe(MARKER_ROW_HEIGHT);
  });

  it("keeps the quiet marker row on a short touch screen, so the corner cell stays 48 px", () => {
    const rows = markerRows(base);
    expect(markerLaneHeight(rows)).toBe(24);
    expect(RULER_HEIGHT + markerLaneHeight(rows)).toBe(48);
    expect(markerLaneHeight({ ...rows, clipping: true })).toBe(48);
  });

  it("draws chapters and comments on one lane", () => {
    const chapters = [{ time: 1, title: "Intro" }] as never[];
    const comments = [{ id: "c1" }] as never[];
    expect(markerLaneHeight(markerRows({ ...base, chapters, comments }))).toBe(
      MARKER_ROW_HEIGHT,
    );
    expect(markerRows({ ...base, chapters, comments })).toEqual({
      chapters: true,
      social: false,
      comments: true,
      clipping: false,
    });
  });

  it("draws the three content kinds on one lane", () => {
    expect(
      markerLaneHeight({
        chapters: true,
        social: true,
        comments: true,
        clipping: false,
      }),
    ).toBe(MARKER_ROW_HEIGHT);
  });

  it("adds a clipping row when recording flags exist", () => {
    const flags = [{ id: "a:0", trackId: "t", label: "T", start: 1, end: 2 }];
    expect(markerRows({ ...base, clippingFlags: flags }).clipping).toBe(true);
    expect(
      markerLaneHeight({
        chapters: true,
        social: true,
        comments: true,
        clipping: true,
      }),
    ).toBe(2 * MARKER_ROW_HEIGHT);
  });

  it("keeps the marker lane's own row under the clipping row when only flags exist", () => {
    const rows = {
      chapters: false,
      social: false,
      comments: false,
      clipping: true,
    };
    expect(markerLaneHeight(rows)).toBe(2 * MARKER_ROW_HEIGHT);
  });

  it("scales row and lane height with root font size for large text (#3074)", () => {
    const rows = {
      chapters: true,
      social: false,
      comments: false,
      clipping: false,
    };
    expect(markerLaneHeight(rows, 32)).toBe(48);
    expect(markerLaneHeight({ ...rows, clipping: true }, 32)).toBe(96);
  });
});

import { describe, expect, it } from "vitest";
import { programOverlay } from "../test/programFixtures";
import {
  draggedOverlay,
  type OverlayDragInput,
  overlayDragCommand,
  overlayLines,
  overlayRowsOf,
} from "./overlayGeometry";

const origin = programOverlay("o", 10, 14);
const drag = (extra: Partial<OverlayDragInput>) =>
  draggedOverlay({
    origin,
    grip: "move",
    deltaSec: 0,
    others: [],
    endSec: 60,
    ticks: [],
    pxPerSec: 10,
    ...extra,
  });

describe("draggedOverlay", () => {
  it("moves with its length, inside the show", () => {
    expect(drag({ deltaSec: 3 })).toEqual({ start: 13, end: 17 });
    expect(drag({ deltaSec: -30 })).toEqual({ start: 0, end: 4 });
    expect(drag({ deltaSec: 300 })).toEqual({ start: 56, end: 60 });
  });

  it("stops at a neighbour, and jumps over it to the nearer side", () => {
    const others = [{ start: 20, end: 30 }];
    expect(drag({ deltaSec: 9, others })).toEqual({ start: 16, end: 20 });
    expect(drag({ deltaSec: 14, others })).toEqual({ start: 30, end: 34 });
  });

  it("never lands in room that is too short", () => {
    const others = [
      { start: 0, end: 10 },
      { start: 14, end: 20 },
      { start: 22, end: 60 },
    ];
    expect(drag({ deltaSec: 11, others })).toEqual({ start: 10, end: 14 });
  });

  it("keeps to a gap that it fills but for a rounding error", () => {
    const tight = programOverlay("o", 10, 11.370000000000001);
    const others = [
      { start: 5, end: 10 },
      { start: 11.37, end: 15 },
    ];
    expect(drag({ origin: tight, deltaSec: 0.2, others }).start).toBe(10);
  });

  it("stays put when it lies past the end of the show", () => {
    expect(drag({ endSec: 12 })).toEqual({ start: 10, end: 14 });
    expect(drag({ endSec: 12, grip: "trim-out", deltaSec: 5 })).toEqual({
      start: 10,
      end: 14,
    });
  });

  it("trims one edge, up to its neighbours and the shortest length", () => {
    const others = [
      { start: 2, end: 8 },
      { start: 16, end: 18 },
    ];
    const trim = (grip: "trim-in" | "trim-out", deltaSec: number) =>
      drag({ grip, deltaSec, others });
    expect(trim("trim-in", 1)).toEqual({ start: 11, end: 14 });
    expect(trim("trim-in", -5)).toEqual({ start: 8, end: 14 });
    expect(trim("trim-in", 50)).toEqual({ start: 13.95, end: 14 });
    expect(trim("trim-out", 9)).toEqual({ start: 10, end: 16 });
    expect(trim("trim-out", -9)).toEqual({ start: 10, end: 10.05 });
  });

  it("starts b-roll no sooner than its first picture", () => {
    const clip = programOverlay("o", 10, 14, {
      kind: "broll",
      source_start: 1,
    });
    expect(drag({ origin: clip, grip: "trim-in", deltaSec: -6 }).start).toBe(9);
    expect(drag({ origin: clip, deltaSec: -6 }).start).toBe(4);
  });

  it("is pulled to a time 8 px away, by either end", () => {
    expect(drag({ deltaSec: 4.5, ticks: [15] }).start).toBe(15);
    expect(drag({ deltaSec: 4.5, ticks: [19] }).end).toBe(19);
    expect(drag({ deltaSec: 4.1, ticks: [15] }).start).toBeCloseTo(14.1);
    expect(drag({ grip: "trim-out", deltaSec: 1.5, ticks: [15] }).end).toBe(15);
  });
});

describe("overlayDragCommand", () => {
  it("sends a move, or the one edge that was trimmed, or nothing", () => {
    expect(overlayDragCommand(origin, "move", { start: 12, end: 16 })).toEqual({
      kind: "move",
      payload: { overlay_id: "o", start: 12 },
    });
    expect(
      overlayDragCommand(origin, "trim-in", { start: 12, end: 14 }),
    ).toEqual({ kind: "trim", payload: { overlay_id: "o", start: 12 } });
    expect(
      overlayDragCommand(origin, "trim-out", { start: 10, end: 13 }),
    ).toEqual({ kind: "trim", payload: { overlay_id: "o", end: 13 } });
    expect(
      overlayDragCommand(origin, "move", { start: 10, end: 14 }),
    ).toBeNull();
  });
});

describe("overlay rows", () => {
  it("puts the top row first and draws at most three lines", () => {
    const rows = [0, 5, 0, 2, 9].map((row) => ({ row }));
    expect(overlayRowsOf(rows)).toEqual([9, 5, 2, 0]);
    expect(overlayLines(rows)).toBe(3);
    expect(overlayLines(rows.slice(0, 2))).toBe(2);
    expect(overlayLines(undefined)).toBe(0);
  });
});

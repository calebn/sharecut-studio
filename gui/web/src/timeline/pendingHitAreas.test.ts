import { describe, expect, it } from "vitest";
import {
  type PendingHitSpan,
  pendingHitAreas,
  pendingHitBox,
} from "./pendingHitAreas";

const span = (key: string, startPx: number, endPx: number): PendingHitSpan => ({
  key,
  startPx,
  endPx,
});

describe("pendingHitAreas", () => {
  it("grows a lone narrow span to the minimum around its centre", () => {
    const areas = pendingHitAreas([span("a", 100, 112)], 44, 1000);
    expect(areas.get("a")).toEqual({ leftPx: 84, rightPx: 128 });
  });

  it("keeps the grown span inside the canvas at both ends", () => {
    const areas = pendingHitAreas(
      [span("start", 0, 2), span("end", 998, 1000)],
      44,
      1000,
    );
    expect(areas.get("start")).toEqual({ leftPx: 0, rightPx: 44 });
    expect(areas.get("end")).toEqual({ leftPx: 956, rightPx: 1000 });
  });

  it("leaves a span that already meets the minimum as drawn", () => {
    const areas = pendingHitAreas([span("wide", 100, 200)], 44, 1000);
    expect(areas.get("wide")).toEqual({ leftPx: 100, rightPx: 200 });
  });

  it("splits close narrow spans at the midpoint of their centres without overlap", () => {
    const areas = pendingHitAreas(
      [span("a", 135, 147), span("b", 141, 153), span("c", 146, 158)],
      44,
      1000,
    );
    const a = areas.get("a");
    const b = areas.get("b");
    const c = areas.get("c");
    expect(a?.rightPx).toBe(b?.leftPx);
    expect(b?.rightPx).toBe(c?.leftPx);
    expect(a?.rightPx).toBeCloseTo(144, 5);
    expect(b?.rightPx).toBeCloseTo(149.5, 5);
    for (const area of [a, b, c]) {
      expect(area?.rightPx).toBeGreaterThanOrEqual(area?.leftPx ?? 0);
    }
  });

  it("stops a narrow span at the edge of a wide neighbour", () => {
    const areas = pendingHitAreas(
      [span("wide", 100, 300), span("narrow", 310, 322)],
      44,
      1000,
    );
    expect(areas.get("wide")).toEqual({ leftPx: 100, rightPx: 300 });
    expect(areas.get("narrow")?.leftPx).toBe(300);
  });

  it("lets a narrow span inside a wide one keep its full reach", () => {
    const areas = pendingHitAreas(
      [span("wide", 100, 300), span("inner", 194, 206)],
      44,
      1000,
    );
    expect(areas.get("inner")).toEqual({ leftPx: 178, rightPx: 222 });
  });

  it("reads each of a thousand narrow spans a few times, not once for every other", () => {
    let reads = 0;
    const spans = Array.from({ length: 1000 }, (_, i) => ({
      key: `s${i}`,
      get startPx() {
        reads += 1;
        return i * 30;
      },
      get endPx() {
        reads += 1;
        return i * 30 + 10;
      },
    }));
    const areas = pendingHitAreas(spans, 44, 100_000);
    expect(areas.get("s500")).toEqual({ leftPx: 14_990, rightPx: 15_020 });
    expect(reads).toBeLessThan(spans.length * 20);
  });

  it("does not split spans that share a centre", () => {
    const areas = pendingHitAreas(
      [span("a", 100, 112), span("b", 100, 112)],
      44,
      1000,
    );
    expect(areas.get("a")).toEqual(areas.get("b"));
  });

  it("matches brute-force across randomized overlapping, nested, and adjacent spans", () => {
    const bruteForce = (
      spans: readonly PendingHitSpan[],
      minPx: number,
      canvasWidthPx: number,
    ) => {
      const areas = new Map<string, { leftPx: number; rightPx: number }>();
      const isNarrow = (s: PendingHitSpan) => s.endPx - s.startPx < minPx;
      const centreOf = (s: PendingHitSpan) => (s.startPx + s.endPx) / 2;
      const wide = spans.filter((s) => !isNarrow(s));
      const centres = [...new Set(spans.filter(isNarrow).map(centreOf))].sort(
        (a, b) => a - b,
      );
      const centreAt = new Map(centres.map((c, i) => [c, i]));
      for (const s of spans) {
        if (!isNarrow(s)) {
          areas.set(s.key, { leftPx: s.startPx, rightPx: s.endPx });
          continue;
        }
        const centre = centreOf(s);
        const room = Math.min(minPx, canvasWidthPx);
        let leftPx = Math.min(
          Math.max(centre - room / 2, 0),
          canvasWidthPx - room,
        );
        let rightPx = leftPx + room;
        const at = centreAt.get(centre)!;
        const prev = centres[at - 1];
        const next = centres[at + 1];
        if (prev !== undefined) leftPx = Math.max(leftPx, (prev + centre) / 2);
        if (next !== undefined)
          rightPx = Math.min(rightPx, (next + centre) / 2);
        for (const w of wide) {
          if (w.startPx <= centre && centre <= w.endPx) continue;
          if (centreOf(w) < centre) leftPx = Math.max(leftPx, w.endPx);
          else rightPx = Math.min(rightPx, w.startPx);
        }
        areas.set(s.key, { leftPx, rightPx: Math.max(leftPx, rightPx) });
      }
      return areas;
    };

    let seed = 0x51a7beef;
    const next = () => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 0x1_0000_0000;
    };

    for (let trial = 0; trial < 5; trial++) {
      const spans: PendingHitSpan[] = [];
      for (let i = 0; i < 600; i++) {
        const startPx = Math.floor(next() * 20_000);
        const width =
          i % 5 === 0 ? 44 + Math.floor(next() * 200) : Math.floor(next() * 43);
        spans.push(span(`p${i}`, startPx, startPx + width));
      }
      // Include explicit nested, overlapping, and exact-boundary wide/narrow pairs.
      spans.push(
        span("outer-wide", 100, 400),
        span("inner-wide", 150, 260),
        span("overlap-wide", 240, 350),
        span("edge-narrow", 395, 405),
        span("inside-narrow", 270, 280),
      );
      const expected = bruteForce(spans, 44, 21_000);
      const actual = pendingHitAreas(spans, 44, 21_000);
      expect(actual).toEqual(expected);
    }
  });
});

describe("pendingHitBox", () => {
  const area = { leftPx: 10, rightPx: 54 };

  it("centres the box on the hit area", () => {
    expect(pendingHitBox(area, false, 30, 12)).toEqual({ left: 32, width: 44 });
  });

  it("follows the drawn region while dragging or without an area", () => {
    expect(pendingHitBox(area, true, 30, 12)).toEqual({ left: 30, width: 12 });
    expect(pendingHitBox(undefined, false, 30, 12)).toEqual({
      left: 30,
      width: 12,
    });
  });
});

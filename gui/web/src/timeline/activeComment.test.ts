import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { sampleComment } from "../test/fixtures";
import type { TimelineComment } from "../types/project";
import { activeCommentId } from "./activeComment";

const INSTANT_EPS = 0.35;

function referenceActiveCommentId(
  comments: readonly TimelineComment[],
  playheadSec: number,
  selectedCommentId: string | null,
): string | null {
  const hits = comments.filter((c) => {
    const start = c.timeline_start;
    const end =
      c.timeline_end != null && c.timeline_end > start
        ? c.timeline_end
        : start + INSTANT_EPS;
    return playheadSec >= start && playheadSec <= end;
  });
  if (hits.length === 0) return null;
  if (hits.some((c) => c.id === selectedCommentId)) return selectedCommentId;
  return hits.reduce((best, c) => {
    const bestDist = Math.abs(best.timeline_start - playheadSec);
    const dist = Math.abs(c.timeline_start - playheadSec);
    return dist < bestDist ? c : best;
  }).id;
}

describe("activeCommentId edge & randomized parity", () => {
  it("handles empty arrays, non-finite playhead, instant comments, equal-start ties, and duplicate IDs", () => {
    expect(activeCommentId([], 5, null)).toBeNull();
    const comments = [
      sampleComment({
        id: "dup",
        timeline_start: 1,
        timeline_end: 2,
      }),
      sampleComment({
        id: "tie-first",
        timeline_start: 5,
        timeline_end: 8,
      }),
      sampleComment({
        id: "tie-second",
        timeline_start: 5,
        timeline_end: 9,
      }),
      sampleComment({
        id: "instant",
        timeline_start: 12,
        timeline_end: null,
      }),
      sampleComment({
        id: "dup",
        timeline_start: 10,
        timeline_end: 15,
      }),
    ];

    expect(activeCommentId(comments, Number.NaN, null)).toBeNull();
    expect(
      activeCommentId(comments, Number.POSITIVE_INFINITY, null),
    ).toBeNull();
    expect(activeCommentId(comments, 5.5, null)).toBe("tie-first");
    expect(activeCommentId(comments, 12.2, null)).toBe("instant");
    // Second "dup" entry covers 12.2 even though first "dup" does not.
    expect(activeCommentId(comments, 12.2, "dup")).toBe("dup");
    // Unselected missing ID falls back to nearest start.
    expect(activeCommentId(comments, 12.2, "missing")).toBe("instant");
  });

  it("matches brute-force reference across randomized overlapping, nested, unsorted, and duplicate-ID inputs", async () => {
    const commentArb = fc.record({
      id: fc.constantFrom("c0", "c1", "c2", "c3", "c4", "c5", "dup"),
      start: fc.double({
        min: -10,
        max: 100,
        noNaN: true,
        noDefaultInfinity: true,
      }),
      endOffset: fc.oneof(
        fc.constant(null),
        fc.double({ min: -2, max: 25, noNaN: true, noDefaultInfinity: true }),
      ),
    });

    await fc.assert(
      fc.property(
        fc.array(commentArb, { minLength: 0, maxLength: 40 }),
        fc.double({ min: -15, max: 120, noNaN: true, noDefaultInfinity: true }),
        fc.constantFrom<string | null>(null, "c0", "c2", "dup", "absent"),
        (raw, t, selectedId) => {
          const comments = raw.map((r, idx) =>
            sampleComment({
              id: r.id,
              body: `b-${idx}`,
              timeline_start: r.start,
              timeline_end: r.endOffset === null ? null : r.start + r.endOffset,
            }),
          );
          const got = activeCommentId(comments, t, selectedId);
          const expected = referenceActiveCommentId(comments, t, selectedId);
          expect(got).toBe(expected);
          // Re-querying hits WeakMap cache with identical result.
          expect(activeCommentId(comments, t, selectedId)).toBe(expected);
        },
      ),
      { numRuns: 300 },
    );
  });
});

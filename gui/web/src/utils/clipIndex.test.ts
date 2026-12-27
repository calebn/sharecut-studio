import { describe, expect, it } from "vitest";
import { clipRow } from "../test/fixtures";
import { clipIndex } from "./clipIndex";

describe("clipIndex", () => {
  it("caches per-lane ClipRow[] identity via WeakMap and supports empty arrays", () => {
    const emptyA = clipIndex([]);
    const emptyB = clipIndex([]);
    expect(emptyA).toBe(emptyB);
    expect(emptyA.byId.size).toBe(0);
    expect(emptyA.overlappingSource(0, 10)).toEqual([]);
    expect(emptyA.overlappingTimeline(0, 10)).toEqual([]);
    expect(emptyA.sourceStartBetween(0, 10)).toEqual([]);
    expect(emptyA.sourceEndBetween(0, 10)).toEqual([]);

    const clips = [
      clipRow({
        id: "c1",
        source_start: 0,
        source_end: 5,
        timeline_start: 0,
        timeline_end: 5,
      }),
    ];
    expect(clipIndex(clips)).toBe(clipIndex(clips));
    expect(clipIndex([...clips])).not.toBe(clipIndex(clips));
  });

  it("keeps first clip on duplicate id and resolves intervals with a long spanning clip", () => {
    const span = clipRow({
      id: "dup",
      source_start: 0,
      source_end: 10000,
      timeline_start: 100,
      timeline_end: 10100,
    });
    const dupSecond = clipRow({
      id: "dup",
      source_start: 9000,
      source_end: 9010,
      timeline_start: 0,
      timeline_end: 10,
    });
    const later = clipRow({
      id: "late",
      source_start: 9002,
      source_end: 9008,
      timeline_start: 20,
      timeline_end: 26,
    });
    const before = clipRow({
      id: "early",
      source_start: 10,
      source_end: 12,
      timeline_start: 30,
      timeline_end: 32,
    });

    const clips = [later, span, before, dupSecond];
    const index = clipIndex(clips);

    expect(index.byId.get("dup")).toBe(span);
    expect(index.byId.get("late")).toBe(later);

    const srcHits = index
      .overlappingSource(9003, 9004)
      .map((entry) => entry.clip.id)
      .sort();
    expect(srcHits).toEqual(["dup", "dup", "late"]);

    const tlHits = index
      .overlappingTimeline(22, 24)
      .map((entry) => entry.clip.id);
    expect(tlHits).toEqual(["late"]);

    expect(
      index.sourceStartBetween(9000, 9002).map((entry) => entry.clip.id),
    ).toEqual(["dup", "late"]);
    expect(
      index.sourceEndBetween(11.9, 12.1).map((entry) => entry.clip.id),
    ).toEqual(["early"]);
  });
});

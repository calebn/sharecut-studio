import { describe, expect, it } from "vitest";
import { importEntry, waitingKit } from "./fixtures";
import { countsLine, distinctSegmentCount, markLanded } from "./importMessages";

describe("distinctSegmentCount and countsLine", () => {
  it("counts distinct segments rather than kit entries when a segment is reused", () => {
    const reused = waitingKit({
      entry_count: 3,
      counts: { added: 2, new_version: 0, unchanged: 0 },
      entries: [
        importEntry({ position: 1, segment_id: "bed-1", name: "Bed" }),
        importEntry({ position: 2, segment_id: "talk-1", name: "Talk" }),
        importEntry({ position: 3, segment_id: "bed-1", name: "Bed" }),
      ],
    });
    expect(distinctSegmentCount(reused)).toBe(2);
    expect(countsLine(reused)).toBe("2 segments: 2 new");
  });
});

describe("markLanded", () => {
  it("matches landed entries by segment_id even when entries are out of order", () => {
    const outOfOrder = waitingKit({
      entry_count: 2,
      counts: { added: 2, new_version: 0, unchanged: 0 },
      entries: [
        importEntry({ position: 2, segment_id: "outro-2", name: "Outro" }),
        importEntry({ position: 1, segment_id: "intro-1", name: "Intro" }),
      ],
    });
    const next = markLanded(outOfOrder, ["intro-1"]);
    expect(next.entries.map((e) => [e.segment_id, e.outcome])).toEqual([
      ["outro-2", "added"],
      ["intro-1", "unchanged"],
    ]);
    expect(next.counts).toEqual({
      added: 1,
      new_version: 0,
      unchanged: 1,
    });
  });

  it("marks every reused entry unchanged while decrementing counts at most once per distinct segment_id", () => {
    const reused = waitingKit({
      entry_count: 3,
      counts: { added: 2, new_version: 0, unchanged: 0 },
      entries: [
        importEntry({ position: 1, segment_id: "bed-1", name: "Bed" }),
        importEntry({ position: 2, segment_id: "talk-1", name: "Talk" }),
        importEntry({ position: 3, segment_id: "bed-1", name: "Bed" }),
      ],
    });
    const next = markLanded(reused, ["bed-1"]);
    expect(next.entries.map((e) => [e.segment_id, e.outcome])).toEqual([
      ["bed-1", "unchanged"],
      ["talk-1", "added"],
      ["bed-1", "unchanged"],
    ]);
    expect(next.counts).toEqual({
      added: 1,
      new_version: 0,
      unchanged: 1,
    });
  });
});

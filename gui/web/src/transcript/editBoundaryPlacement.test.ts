import { describe, expect, it } from "vitest";
import type { EditBoundaryView } from "../types/project";
import {
  indexBoundaryPlacements,
  type PlacementTurn,
  placeEditBoundaries,
} from "./editBoundaryPlacement";

function boundary(
  overrides: Partial<EditBoundaryView> &
    Pick<EditBoundaryView, "id" | "track_id" | "timeline_join_sec">,
): EditBoundaryView {
  return {
    left_clip_id: "L",
    right_clip_id: "R",
    cutaway_source_start: 0,
    cutaway_source_end: 0,
    has_cutaway: false,
    cutaway_word_ids: [],
    ...overrides,
  };
}

describe("placeEditBoundaries", () => {
  it("places every join once, including mid-turn joins", () => {
    const turns: PlacementTurn[] = [
      {
        trackId: "host",
        words: [
          { timelineStart: 0, timelineEnd: 1 },
          { timelineStart: 1, timelineEnd: 2 },
          { timelineStart: 2, timelineEnd: 3 },
        ],
      },
      {
        trackId: "guest",
        words: [{ timelineStart: 3, timelineEnd: 5 }],
      },
      {
        trackId: "host",
        words: [
          { timelineStart: 10, timelineEnd: 11 },
          { timelineStart: 11, timelineEnd: 12 },
        ],
      },
    ];
    const boundaries = [
      boundary({
        id: "eb-mid",
        track_id: "host",
        timeline_join_sec: 2.0,
      }),
      boundary({
        id: "eb-late",
        track_id: "host",
        timeline_join_sec: 11.5,
      }),
      boundary({
        id: "eb-guest",
        track_id: "guest",
        timeline_join_sec: 5.0,
      }),
    ];

    const placed = placeEditBoundaries(turns, boundaries);
    expect(placed).toHaveLength(3);
    expect(new Set(placed.map((p) => p.boundary.id)).size).toBe(3);

    const mid = placed.find((p) => p.boundary.id === "eb-mid")!;
    expect(mid.turnIndex).toBe(0);
    expect(mid.afterWordIndex).toBe(1); // after word ending at 2

    const late = placed.find((p) => p.boundary.id === "eb-late")!;
    expect(late.turnIndex).toBe(2);
    expect(late.afterWordIndex).toBe(0); // after word ending at 11

    const guest = placed.find((p) => p.boundary.id === "eb-guest")!;
    expect(guest.turnIndex).toBe(1);
    expect(guest.afterWordIndex).toBe(0);
  });

  it("indexes placements for render lookup", () => {
    const turns: PlacementTurn[] = [
      {
        trackId: "host",
        words: [
          { timelineStart: 0, timelineEnd: 1 },
          { timelineStart: 1, timelineEnd: 2 },
        ],
      },
    ];
    const placed = placeEditBoundaries(turns, [
      boundary({ id: "a", track_id: "host", timeline_join_sec: 1 }),
      boundary({ id: "b", track_id: "host", timeline_join_sec: 2 }),
    ]);
    const indexed = indexBoundaryPlacements(placed);
    expect(
      indexed
        .get(0)
        ?.get(0)
        ?.map((b) => b.id),
    ).toEqual(["a"]);
    expect(
      indexed
        .get(0)
        ?.get(1)
        ?.map((b) => b.id),
    ).toEqual(["b"]);
  });

  it("skips boundaries for tracks with no turns", () => {
    const placed = placeEditBoundaries(
      [{ trackId: "host", words: [{ timelineStart: 0, timelineEnd: 1 }] }],
      [boundary({ id: "x", track_id: "missing", timeline_join_sec: 1 })],
    );
    expect(placed).toHaveLength(0);
  });

  it("takes the last word that ends by the join, also when the words are out of order", () => {
    const placed = placeEditBoundaries(
      [
        {
          trackId: "host",
          words: [
            { timelineStart: 4, timelineEnd: 9 },
            { timelineStart: 0, timelineEnd: 1 },
            { timelineStart: Number.POSITIVE_INFINITY, timelineEnd: 20 },
            { timelineStart: 2, timelineEnd: 3 },
            { timelineStart: 5, timelineEnd: 6 },
          ],
        },
      ],
      [
        boundary({ id: "none", track_id: "host", timeline_join_sec: 0.5 }),
        boundary({ id: "mid", track_id: "host", timeline_join_sec: 4 }),
        boundary({ id: "all", track_id: "host", timeline_join_sec: 30 }),
      ],
    );
    expect(placed.map((p) => [p.boundary.id, p.afterWordIndex])).toEqual([
      ["none", -1],
      ["mid", 3],
      ["all", 4],
    ]);
  });

  it("picks the last turn that starts by the join, and the first turn when none does", () => {
    const turn = (trackId: string, start: number): PlacementTurn => ({
      trackId,
      words: [{ timelineStart: start, timelineEnd: start + 1 }],
    });
    const placed = placeEditBoundaries(
      [turn("host", 8), turn("guest", 1), turn("host", 3), turn("host", 12)],
      [
        boundary({ id: "before", track_id: "host", timeline_join_sec: 2 }),
        boundary({ id: "between", track_id: "host", timeline_join_sec: 9 }),
      ],
    );
    expect(placed.map((p) => [p.boundary.id, p.turnIndex])).toEqual([
      ["before", 0],
      ["between", 2],
    ]);
  });

  it("allows a little slack at the join, and lets an empty last turn take it", () => {
    const words = [
      { timelineStart: 0, timelineEnd: 5.03 },
      { timelineStart: 5.03, timelineEnd: 5.06 },
    ];
    const at5 = [boundary({ id: "b", track_id: "host", timeline_join_sec: 5 })];
    const placed = (turns: PlacementTurn[]) =>
      placeEditBoundaries(turns, at5).map((p) => [
        p.turnIndex,
        p.afterWordIndex,
      ]);
    expect(placed([{ trackId: "host", words }])).toEqual([[0, 0]]);
    const next = (start: number) => ({
      trackId: "host",
      words: [{ timelineStart: start, timelineEnd: 9 }],
    });
    expect(placed([{ trackId: "host", words }, next(5.0005)])).toEqual([
      [1, -1],
    ]);
    expect(placed([{ trackId: "host", words }, next(5.01)])).toEqual([[0, 0]]);
    expect(
      placed([
        { trackId: "host", words },
        { trackId: "host", words: [] },
      ]),
    ).toEqual([[1, -1]]);
  });

  it("reads one speaker's words a few times, not once for every cut", () => {
    let reads = 0;
    const words = Array.from({ length: 2000 }, (_, i) => ({
      get timelineStart() {
        reads += 1;
        return i;
      },
      get timelineEnd() {
        reads += 1;
        return i + 0.9;
      },
    }));
    const boundaries = Array.from({ length: 500 }, (_, i) =>
      boundary({ id: `b${i}`, track_id: "host", timeline_join_sec: i * 4 + 1 }),
    );
    const placed = placeEditBoundaries(
      [{ trackId: "host", words }],
      boundaries,
    );
    expect(placed[250]?.afterWordIndex).toBe(1000);
    expect(reads).toBeLessThan(words.length * 10);
  });
});

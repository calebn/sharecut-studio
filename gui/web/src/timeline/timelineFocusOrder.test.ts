import { describe, expect, it } from "vitest";
import {
  activeLaneFor,
  jumpLaneItem,
  type LaneItem,
  nextLaneItem,
  orderLaneItems,
} from "./timelineFocusOrder";

const item = (id: string, start: number): LaneItem => ({ id, start });

describe("orderLaneItems", () => {
  it("sorts by start time and keeps input order for equal starts", () => {
    const ordered = orderLaneItems([
      item("c", 15.2),
      item("a", 2),
      item("b2", 10),
      item("b1", 10),
    ]);
    expect(ordered.map((i) => i.id)).toEqual(["a", "b2", "b1", "c"]);
  });

  it("does not mutate its input", () => {
    const input = [item("b", 5), item("a", 1)];
    orderLaneItems(input);
    expect(input.map((i) => i.id)).toEqual(["b", "a"]);
  });

  it("returns an empty list for no items", () => {
    expect(orderLaneItems([])).toEqual([]);
  });
});

describe("nextLaneItem", () => {
  const lanes = [
    [item("r0", 0), item("r1", 10), item("r2", 20)],
    [item("g0", 0), item("g1", 12), item("g2", 30)],
    [item("x0", 18)],
  ];

  it("moves down to the nearest-by-start item in the next lane", () => {
    expect(nextLaneItem(lanes, 0, "r1", 1)).toEqual({
      lane: 1,
      item: item("g1", 12),
    });
  });

  it("moves up to the nearest-by-start item in the previous lane", () => {
    expect(nextLaneItem(lanes, 1, "g2", -1)).toEqual({
      lane: 0,
      item: item("r2", 20),
    });
  });

  it("breaks an exact tie toward the earlier item", () => {
    const tied = [[item("a", 5)], [item("early", 2), item("late", 8)]];
    expect(nextLaneItem(tied, 0, "a", 1)?.item.id).toBe("early");
  });

  it("returns null past the first and last lane", () => {
    expect(nextLaneItem(lanes, 0, "r0", -1)).toBeNull();
    expect(nextLaneItem(lanes, 2, "x0", 1)).toBeNull();
  });

  it("skips empty lanes", () => {
    const gap = [[item("a", 3)], [], [item("b", 4)]];
    expect(nextLaneItem(gap, 0, "a", 1)).toEqual({
      lane: 2,
      item: item("b", 4),
    });
  });

  it("returns null when the source item is not in its lane", () => {
    expect(nextLaneItem(lanes, 0, "missing", 1)).toBeNull();
  });
});

describe("activeLaneFor", () => {
  const laneIds = ["reference", "guest", "music"];

  it("is the selected track's lane", () => {
    expect(activeLaneFor(laneIds, ["guest"])).toBe("guest");
  });

  it("is the first lane in lane order when several tracks are selected", () => {
    expect(activeLaneFor(laneIds, ["music", "guest"])).toBe("guest");
  });

  it("is the first lane when nothing is selected", () => {
    expect(activeLaneFor(laneIds, [])).toBe("reference");
  });

  it("ignores selected tracks that have no lane", () => {
    expect(activeLaneFor(laneIds, ["gone"])).toBe("reference");
  });

  it("is null without lanes", () => {
    expect(activeLaneFor([], ["guest"])).toBeNull();
  });
});

describe("jumpLaneItem", () => {
  const lane = Array.from({ length: 25 }, (_, i) => item(`i${i}`, i));

  it("jumps ten items later", () => {
    expect(jumpLaneItem(lane, "i3", 1)?.id).toBe("i13");
  });

  it("jumps ten items earlier", () => {
    expect(jumpLaneItem(lane, "i14", -1)?.id).toBe("i4");
  });

  it("clamps at the last and first item", () => {
    expect(jumpLaneItem(lane, "i20", 1)?.id).toBe("i24");
    expect(jumpLaneItem(lane, "i24", 1)?.id).toBe("i24");
    expect(jumpLaneItem(lane, "i4", -1)?.id).toBe("i0");
  });

  it("returns null for an unknown item", () => {
    expect(jumpLaneItem(lane, "missing", 1)).toBeNull();
  });
});

describe("nextLaneItem by overlap", () => {
  const span = (id: string, start: number, end: number): LaneItem => ({
    id,
    start,
    end,
  });
  const lanes = [
    [span("r15", 15, 15.4), span("r30", 30, 30.4)],
    [span("clip", 0, 60), span("g30", 30, 30.4)],
  ];

  it("prefers the item that covers the start over a nearer start", () => {
    const nearer = [
      [span("r15", 15, 15.4)],
      [span("clip", 0, 60), span("near", 14, 14.4)],
    ];
    expect(nextLaneItem(nearer, 0, "r15", 1)?.item.id).toBe("clip");
  });

  it("prefers the innermost covering item", () => {
    expect(nextLaneItem(lanes, 0, "r30", 1)?.item.id).toBe("g30");
  });

  it("falls back to the nearest start when nothing covers it", () => {
    const apart = [[span("a", 5, 6)], [span("b", 20, 21), span("c", 8, 9)]];
    expect(nextLaneItem(apart, 0, "a", 1)?.item.id).toBe("c");
  });
});

describe("activeLaneFor with items", () => {
  const has = (id: string) => id !== "empty";

  it("skips an empty first lane", () => {
    expect(activeLaneFor(["empty", "b"], [], has)).toBe("b");
  });

  it("keeps a selected lane only when it has items", () => {
    expect(activeLaneFor(["a", "empty"], ["empty"], has)).toBe("a");
    expect(activeLaneFor(["a", "b"], ["b"], has)).toBe("b");
  });

  it("falls back to the first lane when none has items", () => {
    expect(activeLaneFor(["empty"], [], () => false)).toBe("empty");
  });
});

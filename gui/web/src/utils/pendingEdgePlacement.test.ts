import { describe, expect, it } from "vitest";
import { clipRow } from "../test/fixtures";
import { pendingEdgePlacement } from "./pendingEdgePlacement";

const clip = (id: string, from: number, to: number, at: number) =>
  clipRow({
    id,
    source_start: from,
    source_end: to,
    timeline_start: at,
    timeline_end: at + to - from,
  });

const idAt = (
  clips: ReturnType<typeof clip>[],
  sourceSec: number,
  timelineSec: number,
) => {
  const placement = pendingEdgePlacement(clips, sourceSec, timelineSec);
  return placement?.kind === "clip" ? placement.clip.id : placement;
};

describe("pendingEdgePlacement", () => {
  it("finds the clip that plays the source at that time, in any order", () => {
    const clips = [
      clip("late", 20, 30, 0),
      clip("early", 0, 10, 10),
      clip("again", 22, 24, 20),
    ];
    expect(idAt(clips, 23, 3)).toBe("late");
    expect(idAt(clips, 23, 21)).toBe("again");
    expect(idAt(clips, 5, 15)).toBe("early");
    expect(idAt(clips, 5, 3)).toBeNull();
    expect(idAt(clips, 15, 5)).toBeNull();
  });

  it("takes a clip at either of its edges, and gives nothing when two clips fit", () => {
    const clips = [clip("a", 0, 10, 0)];
    expect(idAt(clips, 0, 0)).toBe("a");
    expect(idAt(clips, 10, 10)).toBe("a");
    expect(idAt(clips, 10.0001, 10)).toBeNull();
    expect(
      idAt([clip("a", 0, 10, 0), clip("b", 10, 20, 10)], 10, 10),
    ).toBeNull();
  });

  it("finds a long clip that starts well before the ones around the point", () => {
    const clips = [
      clip("long", 0, 100, 0),
      ...Array.from({ length: 40 }, (_, i) =>
        clip(`c${i}`, 40 + i / 10, 40.05 + i / 10, 500 + i),
      ),
    ];
    expect(idAt(clips, 60, 60)).toBe("long");
  });

  it("is the point itself when the track has no clips", () => {
    expect(pendingEdgePlacement([], 5, 5)).toEqual({ kind: "identity" });
  });
});

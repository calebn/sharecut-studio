import { describe, expect, it } from "vitest";
import { clipIdsBeforeCut, isCutJoin } from "../edit/joinRender";
import {
  CASES,
  type ShellCase,
  TIMED_CASES,
  timedRow,
} from "../test/timedCases";
import type { ClipRow } from "../types/project";
import { expandTimedRows } from "./timedShells";

describe("expandTimedRows pinned to expand_timed_pieces (#3062)", () => {
  const hole = TIMED_CASES.find((c) => c.name === "hole") as ShellCase;

  it.each(TIMED_CASES)("shells: $name", (c) => {
    const { rows } = expandTimedRows([timedRow(c)]);
    expect(
      rows.map((r) => [
        r.source_start,
        r.source_end,
        r.timeline_start,
        r.fade_in_ms,
        r.fade_out_ms,
        r.fade_in_curve ?? "linear",
        r.fade_out_curve ?? "linear",
        r.join_in_mode,
      ]),
    ).toEqual(
      c.shells?.expect.map(([a, b, t, ...rest]) => [
        a,
        b,
        expect.closeTo(t, 9),
        ...rest,
      ]),
    );
    const drift = c.clip.timing?.drift_ppm ?? 0;
    for (const r of rows) {
      expect(r.timing?.drift_ppm).toBe(drift || undefined);
      expect(r.timeline_end).toBeCloseTo(
        r.timeline_start + (r.source_end - r.source_start) * (1 + drift * 1e-6),
        9,
      );
    }
  });

  it.each(CASES.filter((c) => c.clip.timing?.drift_ppm))(
    "drifting shells keep the clock drift: $name",
    (c) => {
      const { rows } = expandTimedRows([timedRow(c)]);
      expect(
        rows.map((r) => [r.source_start, r.source_end, r.timeline_start]),
      ).toEqual(c.pieces.map(([a, b, t]) => [a, b, expect.closeTo(t, 9)]));
      for (const r of rows) {
        // `ClipTiming.drift_only`: no steps, the same rate.
        expect(r.timing?.steps).toEqual([]);
        expect(r.timing?.drift_ppm).toBe(c.clip.timing?.drift_ppm);
        expect(r.timeline_end).toBeCloseTo(
          r.timeline_start +
            (r.source_end - r.source_start) *
              (1 + (c.clip.timing?.drift_ppm ?? 0) * 1e-6),
          9,
        );
      }
      expect(rows.at(-1)?.timeline_end).toBeCloseTo(c.timeline_end, 9);
    },
  );

  it("returns the same array when no row has timing", () => {
    const plain = [timedRow(CASES[0] as ShellCase)];
    const out = expandTimedRows(plain);
    expect(out.rows).toBe(plain);
    expect(out.parentOf.size).toBe(0);
  });

  it("names shells apart, chains them by join, and maps each back to its parent", () => {
    const { rows, parentOf, firstOf, lastOf } = expandTimedRows([
      timedRow(hole, { join_left_clip_id: null }),
    ]);
    const [first, last] = rows as [ClipRow, ClipRow];
    expect(first.id).not.toBe(last.id);
    expect(last.join_left_clip_id).toBe(first.id);
    expect(first.join_left_clip_id).toBeNull();
    expect(parentOf.get(first.id)).toBe("a");
    expect(parentOf.get(last.id)).toBe("a");
    expect(firstOf.get("a")).toBe(first.id);
    expect(lastOf.get("a")).toBe(last.id);
  });

  it("points a later clip's join at the last shell of a timed parent", () => {
    const next = {
      ...timedRow(hole),
      id: "b",
      timing: undefined,
      timeline_start: 132,
      timeline_end: 140,
      join_in_mode: "cut",
      join_left_clip_id: "a",
    } as ClipRow;
    const { rows, lastOf } = expandTimedRows([timedRow(hole), next]);
    const b = rows.find((r) => r.id === "b") as ClipRow;
    expect(b.join_left_clip_id).toBe(lastOf.get("a"));
    expect(isCutJoin(b)).toBe(true);
    expect(clipIdsBeforeCut(rows)).toEqual(new Set([lastOf.get("a")]));
  });

  it("keeps a single-piece timed clip under its own id", () => {
    const row = timedRow(hole);
    const { rows, parentOf } = expandTimedRows([
      { ...row, timing: { method: "x", micro_fade_ms: 10, steps: [] } },
    ]);
    expect(rows).toHaveLength(1);
    expect((rows[0] as ClipRow).id).toBe("a");
    expect(parentOf.get("a")).toBe("a");
  });
});

import { describe, expect, it } from "vitest";
import { at, first } from "../test/at";
import {
  appliedEditRecord,
  clipRow,
  editBoundary,
  minimalProject,
} from "../test/fixtures";
import type {
  AppliedEditRecord,
  ClipRow,
  EditBoundaryView,
  ProjectView,
} from "../types/project";
import {
  type CutSeam,
  cutSeamsWithin,
  GUEST_HISTORY_ONLY,
  keepPlan,
  keepPlanFor,
  keepPlanForSeams,
  seamById,
  seamsOnTrack,
  seamTitle,
  UNDO_IN_HISTORY,
} from "./seam";

const TRACK = "mira-voice";

function removal(
  id: string,
  sourceStart: number,
  sourceEnd: number,
  overrides: Partial<AppliedEditRecord> = {},
): AppliedEditRecord {
  return appliedEditRecord({
    id,
    operation: "ripple_delete",
    source_start: sourceStart,
    source_end: sourceEnd,
    timeline_start: sourceStart,
    timeline_end: sourceEnd,
    reason: "filler",
    restore: { state: "ready" },
    ...overrides,
  });
}

function project(
  clips: ClipRow[],
  records: AppliedEditRecord[] = [],
  boundaries?: EditBoundaryView[],
): ProjectView {
  const rows =
    boundaries ??
    clips.slice(1).map((right, i) => editBoundary(at(clips, i), right));
  return minimalProject({
    clips: { tracks: { [TRACK]: clips }, clip_count: clips.length },
    edit_boundaries: rows,
    applied_edits: { count: records.length, records },
  });
}

const A = clipRow({
  id: "a",
  source_start: 0,
  source_end: 4,
  timeline_start: 0,
  timeline_end: 4,
});
const B = clipRow({
  id: "b",
  source_start: 6.4,
  source_end: 10,
  timeline_start: 4,
  timeline_end: 7.6,
});
const SPLIT_L = clipRow({
  id: "s1",
  source_start: 0,
  source_end: 5,
  timeline_start: 0,
  timeline_end: 5,
});
const SPLIT_R = clipRow({
  id: "s2",
  source_start: 5,
  source_end: 9,
  timeline_start: 5,
  timeline_end: 9,
});

function onlyCut(seams: readonly { kind: string }[]): CutSeam {
  const seam = first(seams);
  if (seam.kind !== "cut") throw new Error("expected a cut seam");
  return seam as CutSeam;
}

describe("seamsOnTrack", () => {
  it("reads a seam with no cutaway and no record as a split", () => {
    const seams = seamsOnTrack(project([SPLIT_L, SPLIT_R]), TRACK);
    expect(seams).toHaveLength(1);
    const seam = first(seams);
    expect(seam.kind).toBe("split");
    expect(seam.id).toBe("eb:s1:s2");
    expect(seam.joinSec).toBe(5);
    expect(seam.abuts).toBe(true);
    expect(seamTitle(seam)).toBe("Split at 0:05.0");
  });

  it("reads a cutaway with one record as a cut that carries the record", () => {
    const record = removal("r1", 4, 6.4);
    const seam = onlyCut(seamsOnTrack(project([A, B], [record]), TRACK));
    expect(seam.records.map((r) => r.id)).toEqual(["r1"]);
    expect(seam.removedSec).toBeCloseTo(2.4, 6);
    expect(seamTitle(seam)).toBe("2.4 s cut · filler");
  });

  it("names a cut without its source code or author", () => {
    for (const [reason, title] of [
      ["host:range", "2.4 s cut"],
      ["guest:suggest", "2.4 s cut"],
      ["filler:um", '2.4 s cut · Filler word "um"'],
    ] as const) {
      const record = { ...removal("r1", 4, 6.4), reason };
      const seam = onlyCut(seamsOnTrack(project([A, B], [record]), TRACK));
      expect(seamTitle(seam)).toBe(title);
    }
  });

  it("reads a cutaway whose record is gone as a cut with no records", () => {
    const seam = onlyCut(seamsOnTrack(project([A, B]), TRACK));
    expect(seam.records).toEqual([]);
  });

  it("assigns two records cut at one join to that seam", () => {
    const records = [removal("r1", 4, 5), removal("r2", 5, 6.4)];
    const seam = onlyCut(seamsOnTrack(project([A, B], records), TRACK));
    expect(seam.records.map((r) => r.id)).toEqual(["r1", "r2"]);
  });

  it("still matches a record after a roll moved the cutaway edges", () => {
    const rolledLeft = { ...A, source_end: 4.2, timeline_end: 4.2 };
    const rolledRight = { ...B, source_start: 6.6, timeline_start: 4.2 };
    const seam = onlyCut(
      seamsOnTrack(
        project([rolledLeft, rolledRight], [removal("r1", 4, 6.4)]),
        TRACK,
      ),
    );
    expect(seam.records.map((r) => r.id)).toEqual(["r1"]);
  });

  it("matches a record with no source anchors by the join second within 20 ms", () => {
    const record = removal("r1", 0, 0, {
      source_start: null,
      source_end: null,
      timeline_start: 4.01,
      timeline_end: 4.01,
    });
    const seam = onlyCut(seamsOnTrack(project([A, B], [record]), TRACK));
    expect(seam.records.map((r) => r.id)).toEqual(["r1"]);
    const far = { ...record, timeline_start: 4.5, timeline_end: 4.5 };
    expect(
      onlyCut(seamsOnTrack(project([A, B], [far]), TRACK)).records,
    ).toEqual([]);
  });

  it("gives a record whose source repeats to the nearest seam only", () => {
    const c = clipRow({
      id: "c",
      source_start: 0,
      source_end: 4,
      timeline_start: 7.6,
      timeline_end: 11.6,
    });
    const d = clipRow({
      id: "d",
      source_start: 6.4,
      source_end: 10,
      timeline_start: 11.6,
      timeline_end: 15.2,
    });
    const record = removal("r1", 4, 6.4, { timeline_start: 11.6 });
    const seams = seamsOnTrack(
      project(
        [A, B, c, d],
        [record],
        [
          editBoundary(A, B),
          editBoundary(B, c, { has_cutaway: false }),
          editBoundary(c, d),
        ],
      ),
      TRACK,
    );
    const cuts = seams.filter((s) => s.kind === "cut") as CutSeam[];
    expect(cuts.map((s) => [s.id, s.records.length])).toEqual([
      ["eb:a:b", 0],
      ["eb:c:d", 1],
    ]);
  });

  /** Joins `count` clips, the source of each cut set by `spanOf`. */
  function joins(
    count: number,
    spanOf: (at: number) => readonly [number, number],
  ) {
    const clips = Array.from({ length: count + 1 }, (_, i) =>
      clipRow({
        id: `c${i}`,
        source_start: i * 10,
        source_end: i * 10 + 9,
        timeline_start: i * 9,
        timeline_end: (i + 1) * 9,
      }),
    );
    const rows = clips.slice(1).map((right, i) => {
      const [from, to] = spanOf(i);
      return editBoundary(at(clips, i), right, {
        has_cutaway: true,
        cutaway_source_start: from,
        cutaway_source_end: to,
      });
    });
    return { clips, rows };
  }

  it("finds a long cut that starts well before the cuts around the record", () => {
    const { clips, rows } = joins(4, (i) =>
      i === 3 ? [0, 100] : [i * 10, i * 10 + 1],
    );
    const record = removal("r1", 50, 51, { timeline_start: 0 });
    const seams = seamsOnTrack(project(clips, [record], rows), TRACK);
    expect(
      seams.map((s) => (s.kind === "cut" ? s.records.length : null)),
    ).toEqual([0, 0, 0, 1]);
  });

  it.each([
    ["rises", (i: number) => [i * 10 + 9, i * 10 + 10] as const],
    ["falls", (i: number) => [20 - i * 5, 60] as const],
  ])(
    "gives a record the first cut on the track when two are as near, or when it has no time (source order %s)",
    (_order, spanOf) => {
      const { clips, rows } = joins(3, spanOf);
      const counts = (timelineStart: number | null) =>
        seamsOnTrack(
          project(
            clips,
            [removal("r1", 5, 35, { timeline_start: timelineStart })],
            rows,
          ),
          TRACK,
        ).map((s) => (s.kind === "cut" ? s.records.length : null));
      expect(counts(null)).toEqual([1, 0, 0]);
      expect(counts(13.5)).toEqual([1, 0, 0]);
      expect(counts(26)).toEqual([0, 0, 1]);
    },
  );

  it("looks at the cuts near each record, not at every cut for every record", () => {
    const { clips, rows } = joins(400, (i) => [i * 10 + 9, i * 10 + 10]);
    let reads = 0;
    for (const row of rows) {
      const end = row.cutaway_source_end;
      Object.defineProperty(row, "cutaway_source_end", {
        get() {
          reads += 1;
          return end;
        },
      });
    }
    const records = rows.map((row, i) =>
      removal(`r${i}`, row.cutaway_source_start, i * 10 + 10, {
        timeline_start: (i + 1) * 9,
      }),
    );
    const seams = seamsOnTrack(project(clips, records, rows), TRACK);
    expect(
      seams.map((s) => (s.kind === "cut" ? s.records.map((r) => r.id) : [])),
    ).toEqual(records.map((r) => [r.id]));
    expect(reads).toBeLessThan(rows.length * 10);
  });

  it("counts the tracks of a record cut on two tracks", () => {
    const record = removal("r1", 4, 6.4, { track_ids: [TRACK, "tomas-voice"] });
    const seam = onlyCut(seamsOnTrack(project([A, B], [record]), TRACK));
    const plan = keepPlan(seam, "host");
    expect(plan.kind === "restore" && plan.trackCount).toBe(2);
  });

  it("marks a gapped pair as not abutting", () => {
    const gapped = { ...B, timeline_start: 6, timeline_end: 9.6 };
    expect(first(seamsOnTrack(project([A, gapped]), TRACK)).abuts).toBe(false);
  });

  it("takes the join second from the clip rows when the boundary row is stale", () => {
    const stale = editBoundary(SPLIT_L, SPLIT_R, { timeline_join_sec: 1 });
    const rolled = { ...SPLIT_L, timeline_end: 5.2 };
    const seams = seamsOnTrack(project([rolled, SPLIT_R], [], [stale]), TRACK);
    expect(first(seams).joinSec).toBe(5.2);
  });

  it("returns the same array while the inputs keep their identity", () => {
    const view = project([A, B]);
    expect(seamsOnTrack(view, TRACK)).toBe(seamsOnTrack(view, TRACK));
  });
});

describe("seamById", () => {
  it("finds a seam and drops one whose pair is gone", () => {
    const view = project([SPLIT_L, SPLIT_R]);
    expect(seamById(view, "eb:s1:s2")?.kind).toBe("split");
    const merged = project([SPLIT_L], [], [editBoundary(SPLIT_L, SPLIT_R)]);
    expect(seamById(merged, "eb:s1:s2")).toBeNull();
    expect(seamById(view, "eb:nope:nope")).toBeNull();
  });
});

describe("keepPlan", () => {
  function cut(records: AppliedEditRecord[]): CutSeam {
    return onlyCut(seamsOnTrack(project([A, B], records), TRACK));
  }

  it("restores every ready record in one batch", () => {
    expect(
      keepPlan(cut([removal("r1", 4, 5), removal("r2", 5, 6.4)]), "host"),
    ).toEqual({
      kind: "restore",
      ids: ["r1", "r2"],
      trackCount: 1,
    });
  });

  it("plans from a bare record list the same way the seam does", () => {
    const records = [removal("r1", 4, 5), removal("r2", 5, 6.4)];
    expect(keepPlanFor(records, "host")).toEqual(
      keepPlan(cut(records), "host"),
    );
    expect(keepPlanFor([], "guest")).toMatchObject({
      kind: "disabled",
      openHistory: false,
    });
  });

  it("restores a record blocked only by another record in the batch", () => {
    const blocked = removal("r1", 4, 5, {
      restore: {
        state: "blocked",
        code: "overlap",
        message: "Later edit",
        blocked_by: ["r2"],
      },
    });
    expect(keepPlan(cut([blocked, removal("r2", 5, 6.4)]), "host")).toEqual({
      kind: "restore",
      ids: ["r1", "r2"],
      trackCount: 1,
    });
  });

  it("disables with the record message when an outside edit blocks it", () => {
    const blocked = removal("r1", 4, 6.4, {
      restore: {
        state: "blocked",
        code: "overlap",
        message: "Undo the later trim first",
        blocked_by: ["rX"],
      },
    });
    expect(keepPlan(cut([blocked]), "host")).toEqual({
      kind: "disabled",
      reason: "Undo the later trim first",
      openHistory: false,
    });
  });

  it("disables with the record message when a blocked record names no blocker", () => {
    const orphan = removal("r1", 4, 6.4, {
      restore: {
        state: "blocked",
        code: "span_not_present",
        message: "The audio is no longer there",
        blocked_by: [],
      },
    });
    expect(keepPlan(cut([orphan]), "host")).toEqual({
      kind: "disabled",
      reason: "The audio is no longer there",
      openHistory: false,
    });
  });

  it("sends a history-only record or a record-less cut to History", () => {
    const historyOnly = removal("r1", 4, 6.4, {
      restore: { state: "history_only" },
    });
    const expected = {
      kind: "disabled",
      reason: UNDO_IN_HISTORY,
      openHistory: true,
    };
    expect(keepPlan(cut([historyOnly]), "host")).toEqual(expected);
    expect(keepPlan(cut([removal("r2", 4, 5), historyOnly]), "host")).toEqual(
      expected,
    );
    expect(keepPlan(cut([]), "host")).toEqual(expected);
  });

  it("tells a guest a history-only cut cannot be put back, without sending them to an empty History", () => {
    const historyOnly = removal("r1", 4, 6.4, {
      restore: { state: "history_only" },
    });
    expect(keepPlan(cut([historyOnly]), "guest")).toEqual({
      kind: "disabled",
      reason:
        "This cut can't be put back on its own. Undo takes back your own latest change; for anything else, ask the host.",
      openHistory: false,
    });
  });

  it("restores a guest's restorable cut like the host's", () => {
    expect(keepPlan(cut([removal("r1", 4, 5)]), "guest")).toMatchObject({
      kind: "restore",
      ids: ["r1"],
    });
  });
});

describe("cutSeamsWithin", () => {
  const p = () => project([A, B], [removal("r1", 4, 6.4)]);
  const within = (start: number, end: number) =>
    cutSeamsWithin(p(), TRACK, start, end).length;

  it("keeps a join strictly inside the window", () => {
    expect(within(3, 5)).toBe(1);
  });

  it("drops a join exactly at either edge, with the epsilon margin", () => {
    expect(within(4, 6)).toBe(0);
    expect(within(2, 4)).toBe(0);
    expect(within(4 - 0.002, 6)).toBe(1);
    expect(within(2, 4 + 0.002)).toBe(1);
    expect(within(4 - 0.0005, 6)).toBe(0);
  });
});

describe("keepPlanForSeams", () => {
  const C = clipRow({
    id: "c",
    source_start: 12,
    source_end: 14,
    timeline_start: 7.6,
    timeline_end: 9.6,
  });
  const seamsOf = (records: AppliedEditRecord[]) =>
    seamsOnTrack(project([A, B, C], records), TRACK).filter(
      (seam): seam is CutSeam => seam.kind === "cut",
    );
  const ready = () => removal("ready", 4, 6.4);
  const historyOnly = () =>
    removal("hist", 10, 12, { restore: { state: "history_only" } });

  it("restores only the ready seam of a mixed set and reports the other", () => {
    const seams = seamsOf([ready(), historyOnly()]);
    expect(seams).toHaveLength(2);
    const plan = keepPlanForSeams(seams, "host");
    expect(plan).toMatchObject({ kind: "restore", ids: ["ready"] });
    if (plan.kind !== "restore") throw new Error("expected restore");
    expect(plan.restored.map((seam) => seam.records[0]?.id)).toEqual(["ready"]);
    expect(plan.skipped.map((seam) => seam.records[0]?.id)).toEqual(["hist"]);
  });

  it("restores a blocked seam whose blocker is in the set", () => {
    const blocked = removal("ready", 4, 6.4, {
      restore: {
        state: "blocked",
        code: "overlap",
        message: "Later edit",
        blocked_by: ["later"],
      },
    });
    const later = removal("later", 10, 12);
    const plan = keepPlanForSeams(seamsOf([blocked, later]), "host");
    expect(plan).toMatchObject({ kind: "restore", ids: ["ready", "later"] });
  });

  it("skips a blocked seam whose blocker is outside the set", () => {
    const blocked = removal("ready", 4, 6.4, {
      restore: {
        state: "blocked",
        code: "overlap",
        message: "Later edit",
        blocked_by: ["foreign"],
      },
    });
    const plan = keepPlanForSeams(
      seamsOf([blocked, removal("ok", 10, 12)]),
      "host",
    );
    expect(plan).toMatchObject({ kind: "restore", ids: ["ok"] });
    if (plan.kind !== "restore") throw new Error("expected restore");
    expect(plan.skipped).toHaveLength(1);
  });

  it("skips a blocked seam that names no blocker and keeps the ready one", () => {
    const stuck = removal("ready", 4, 6.4, {
      restore: {
        state: "blocked",
        code: "overlap",
        message: "Nothing to undo first",
        blocked_by: [],
      },
    });
    const plan = keepPlanForSeams(
      seamsOf([stuck, removal("ok", 10, 12)]),
      "host",
    );
    expect(plan).toMatchObject({ kind: "restore", ids: ["ok"] });
    if (plan.kind !== "restore") throw new Error("expected restore");
    expect(plan.skipped).toHaveLength(1);
  });

  it("drops a seam whose blocker was itself skipped", () => {
    const blocked = removal("ready", 4, 6.4, {
      restore: {
        state: "blocked",
        code: "overlap",
        message: "Later edit",
        blocked_by: ["hist"],
      },
    });
    const plan = keepPlanForSeams(seamsOf([blocked, historyOnly()]), "host");
    expect(plan).toMatchObject({ kind: "disabled", reason: "Later edit" });
  });

  it("gives the first seam's disabled reason when nothing can come back", () => {
    expect(keepPlanForSeams(seamsOf([historyOnly()]), "host")).toMatchObject({
      kind: "disabled",
      reason: UNDO_IN_HISTORY,
    });
    expect(keepPlanForSeams(seamsOf([historyOnly()]), "guest")).toMatchObject({
      kind: "disabled",
      reason: GUEST_HISTORY_ONLY,
    });
  });
});

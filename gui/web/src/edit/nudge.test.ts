import { describe, expect, it } from "vitest";
import { patchPendingEdit } from "../document/projectPatch";
import { at, first } from "../test/at";
import {
  clipRow,
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../test/fixtures";
import type { PendingEditView, ProjectView } from "../types/project";
import { dbToLinear } from "../utils/audio";
import {
  type NudgeField,
  nudgeAxis,
  nudgeStep,
  previewsAsDraft,
  sameNudgeBase,
  withNudge,
  withNudgeIfUnchanged,
  withNudgeReverted,
} from "./nudge";
import { softBoundaries } from "./nudgeBoundaries";

const left = clipRow({
  id: "a",
  track_id: "host",
  source_start: 0,
  source_end: 10,
  timeline_start: 0,
  timeline_end: 10,
});
const clip = clipRow({
  id: "b",
  track_id: "host",
  source_start: 10,
  source_end: 12,
  timeline_start: 10,
  timeline_end: 12,
  fade_in_ms: 300,
  fade_out_ms: 1500,
});
const right = clipRow({
  id: "c",
  track_id: "host",
  source_start: 12,
  source_end: 40,
  timeline_start: 12,
  timeline_end: 40,
});
const project: ProjectView = minimalProject({
  tracks: [sampleTrack({ id: "host", duration_sec: 60 })],
  clips: { tracks: { host: [left, clip, right] }, clip_count: 3 },
  pending_edits: [
    pendingEditView({
      id: "p1",
      track_id: "host",
      track_ids: ["host"],
      source_start: 20,
      source_end: 23.95,
      source_start_timeline: 20,
      source_end_timeline: 23.95,
      timeline_start: 20,
      timeline_end: 23.95,
      timeline_spans: [{ start: 20, end: 23.95 }],
    }),
    pendingEditView({
      id: "p2",
      track_id: "host",
      track_ids: ["host"],
      source_start: 24,
      source_end: 28,
      source_start_timeline: 24,
      source_end_timeline: 28,
      timeline_start: 24,
      timeline_end: 28,
      timeline_spans: [{ start: 24, end: 28 }],
    }),
  ],
  envelopes: [
    {
      track_id: "host",
      parameter: "volume",
      points: [
        { id: "e1", time: 9.95, value: 1.45 },
        { id: "e2", time: 10.5, value: 1 },
      ],
    },
  ],
});

/** Steps `field` by `delta`, held or fresh, against the soft boundaries. */
function nudge(
  field: NudgeField,
  delta: number,
  held: boolean,
  playheadSec: number | null = null,
  from?: number,
) {
  const axis = nudgeAxis(project, field);
  if (!axis) throw new Error("no axis");
  const boundaries = axis.mover
    ? softBoundaries(project, axis.mover, playheadSec)
    : [];
  return nudgeStep(axis, boundaries, from ?? axis.value, delta, held);
}

const fadeIn: NudgeField = {
  kind: "fade",
  trackId: "host",
  clipId: "b",
  edge: "in",
};
const trimIn: NudgeField = {
  kind: "trim",
  trackId: "host",
  clipId: "b",
  edge: "in",
};
const pointTime: NudgeField = {
  kind: "envelope-time",
  trackId: "host",
  pointId: "e1",
};
const pointLevel: NudgeField = {
  kind: "envelope-level",
  trackId: "host",
  pointId: "e1",
};
const pendingEnd: NudgeField = {
  kind: "pending",
  trackId: "host",
  editId: "p1",
  edge: "end",
};

describe("nudgeStep", () => {
  it("steps a fade, and stops it where it would overlap the other fade or at zero", () => {
    expect(nudge(fadeIn, 10, false)).toEqual({ value: 310, stop: null });
    // 2 s clip, 1.5 s fade out: the fade in can reach 500 ms.
    expect(nudge(fadeIn, 1000, false)).toEqual({
      value: 500,
      stop: { kind: "limit" },
    });
    expect(nudge(fadeIn, -10, true, null, 0)).toEqual({
      value: 0,
      stop: { kind: "limit" },
    });
  });

  it("steps a trim and stops it at the neighbour's source end", () => {
    expect(nudge(trimIn, 0.1, false)).toEqual({ value: 10.1, stop: null });
    expect(nudge(trimIn, -0.1, false)).toEqual({
      value: 10,
      stop: { kind: "limit" },
    });
  });

  it("stops a held step exactly at a neighbouring clip edge; a fresh press crosses it", () => {
    expect(nudge(pointTime, 0.1, true)).toEqual({
      value: 10,
      stop: { kind: "boundary", boundary: { sec: 10, label: "a clip edge" } },
    });
    expect(nudge(pointTime, 0.1, false)).toEqual({ value: 10.05, stop: null });
    // A held run that starts on the edge moves off it freely.
    expect(nudge(pointTime, 0.1, true, null, 10)).toEqual({
      value: 10.1,
      stop: null,
    });
  });

  it("stops a held pending edge at the adjacent pending edit; a fresh press crosses it", () => {
    expect(nudge(pendingEnd, 0.1, true)).toEqual({
      value: 24,
      stop: {
        kind: "boundary",
        boundary: { sec: 24, label: "the pending remove" },
      },
    });
    expect(nudge(pendingEnd, 0.1, false)).toEqual({
      value: 24.05,
      stop: null,
    });
  });

  it("stops a held step at the playhead", () => {
    expect(nudge(pointTime, -0.1, true, 9.9)).toMatchObject({
      value: 9.9,
      stop: { kind: "boundary", boundary: { label: "the playhead" } },
    });
  });

  it("never crosses a hard limit, held or fresh: point order and the level range", () => {
    for (const held of [true, false]) {
      expect(nudge(pointTime, 0.1, held, null, 10.45)).toEqual({
        value: 10.499,
        stop: { kind: "limit" },
      });
      expect(nudge(pointLevel, 0.5, held)).toEqual({
        value: 1.5,
        stop: { kind: "limit" },
      });
    }
  });

  it("steps envelope level in dB, including the explicit silent-point floor transition", () => {
    const levelProject = (value: number) => ({
      ...project,
      envelopes: [
        {
          track_id: "host",
          parameter: "volume",
          points: [
            { id: "e1", time: 9.95, value },
            { id: "e2", time: 10.5, value: 1 },
          ],
        },
      ],
    });
    const axisAt = (value: number) => {
      const axis = nudgeAxis(levelProject(value), pointLevel);
      if (!axis) throw new Error("no envelope axis");
      return axis;
    };

    expect(nudgeStep(axisAt(0.75), [], 0.75, 0.5, false).value).toBeCloseTo(
      0.75 * dbToLinear(0.5),
      6,
    );
    const fromSilence = nudgeStep(axisAt(0), [], 0, 0.5, false);
    expect(fromSilence.value).toBeCloseTo(dbToLinear(-59.5), 6);
    expect(fromSilence.stop).toBeNull();
    expect(nudgeStep(axisAt(0), [], 0, -0.5, false)).toEqual({
      value: 0,
      stop: { kind: "limit" },
    });
    expect(nudgeStep(axisAt(0.0001), [], 0.0001, 0.5, false).value).toBeCloseTo(
      0.0001 * dbToLinear(0.5),
      6,
    );
  });
});

describe("a trim clamps to its own recording (trim_edge_limits)", () => {
  const take1 = clipRow({
    id: "t1",
    track_id: "host",
    source_id: "host_t1",
    recording_key: "rec_host_t1",
    source_duration_sec: 600,
    source_start: 0,
    source_end: 10,
    timeline_start: 0,
    timeline_end: 10,
  });
  const take2 = clipRow({
    id: "t2",
    track_id: "host",
    source_id: "host_t2",
    recording_key: "rec_host_t2",
    source_duration_sec: 60,
    source_start: 3,
    source_end: 9,
    timeline_start: 12,
    timeline_end: 18,
  });
  const takes = minimalProject({
    tracks: [sampleTrack({ id: "host", duration_sec: 600 })],
    clips: { tracks: { host: [take1, take2] }, clip_count: 2 },
  });
  const clampOf = (clipId: string, edge: "in" | "out") => {
    const axis = nudgeAxis(takes, {
      kind: "trim",
      trackId: "host",
      clipId,
      edge,
    });
    if (!axis) throw new Error("no axis");
    return axis.clamp;
  };

  it("lets an end run past the next take's source start, up to its own recording's end", () => {
    expect(clampOf("t1", "out")(100)).toBe(100);
    expect(clampOf("t1", "out")(900)).toBe(600);
  });

  it("stops the last take's end at that take's length, not the track's", () => {
    expect(clampOf("t2", "out")(100)).toBe(60);
  });

  it("lets a start run below the previous take's source end", () => {
    expect(clampOf("t2", "in")(0)).toBe(0);
  });
});

describe("withNudge", () => {
  it("previews a trim as a ripple: later clips on the track move with its end", () => {
    const trimOut: NudgeField = { ...trimIn, edge: "out" };
    const next = withNudge(project, trimOut, 12.5);
    const hostClips = next.clips.tracks.host;
    if (!hostClips) throw new Error("Missing host clips");
    expect(
      hostClips.map((c) => [c.id, c.timeline_start, c.timeline_end]),
    ).toEqual([
      ["a", 0, 10],
      ["b", 10, 12.5],
      ["c", 12.5, 40.5],
    ]);
  });

  it("previews a trim on every dialogue track the ripple moves", () => {
    const guestClip = clipRow({
      id: "g",
      track_id: "guest",
      source_start: 0,
      source_end: 40,
      timeline_start: 0,
      timeline_end: 40,
    });
    const bed = clipRow({
      id: "m",
      track_id: "music",
      source_start: 0,
      source_end: 40,
      timeline_start: 0,
      timeline_end: 40,
    });
    const multi = minimalProject({
      ...project,
      tracks: [
        ...project.tracks,
        sampleTrack({ id: "guest" }),
        sampleTrack({ id: "music", role: "music" }),
      ],
      clips: {
        tracks: { ...project.clips.tracks, guest: [guestClip], music: [bed] },
        clip_count: 5,
      },
    });
    const next = withNudge(multi, { ...trimIn, edge: "out" }, 11.5);
    const spans = (trackId: string) => {
      const trackClips = next.clips.tracks[trackId];
      if (!trackClips) throw new Error(`Missing clips for ${trackId}`);
      return trackClips.map((c) => [
        c.timeline_start,
        c.timeline_end,
        c.source_start,
        c.source_end,
      ]);
    };
    expect(spans("host")).toEqual([
      [0, 10, 0, 10],
      [10, 11.5, 10, 11.5],
      [11.5, 39.5, 12, 40],
    ]);
    // The guest loses the same half second the host's clip does.
    expect(spans("guest")).toEqual([
      [0, 11.5, 0, 11.5],
      [11.5, 39.5, 12, 40],
    ]);
    expect(spans("music")).toEqual([[0, 40, 0, 40]]);
  });

  it("previews a pending edge on its region and an envelope point in order", () => {
    const pending = first(withNudge(project, pendingEnd, 24.05).pending_edits);
    expect([
      pending.source_end,
      pending.timeline_end,
      pending.timeline_spans,
    ]).toEqual([24.05, 24.05, [{ start: 20, end: 24.05 }]]);
    expect(first(withNudge(project, pointLevel, 0.5).envelopes).points).toEqual(
      [
        { id: "e1", time: 9.95, value: 0.5 },
        { id: "e2", time: 10.5, value: 1 },
      ],
    );
  });
});

describe("nudgeAxis", () => {
  it("has no field for a pending split or a missing target", () => {
    const split = minimalProject({
      ...project,
      pending_edits: [
        pendingEditView({ id: "s1", track_id: "host", type: "split" }),
      ],
    });
    expect(
      nudgeAxis(split, {
        kind: "pending",
        trackId: "host",
        editId: "s1",
        edge: "start",
      }),
    ).toBeNull();
    expect(nudgeAxis(project, { ...fadeIn, clipId: "gone" })).toBeNull();
  });
});

describe("sameNudgeBase on a fade", () => {
  const field: NudgeField = {
    kind: "fade",
    trackId: "host",
    clipId: "b",
    edge: "out",
  };
  const withClip = (c: typeof clip): ProjectView => ({
    ...project,
    clips: { ...project.clips, tracks: { host: [left, c, right] } },
  });

  it("breaks when a peer changes only a fade curve", () => {
    const origin = withClip(clip);
    expect(sameNudgeBase(withClip({ ...clip }), origin, field)).toBe(true);
    expect(
      sameNudgeBase(withClip({ ...clip, fade_out_curve: "s" }), origin, field),
    ).toBe(false);
    expect(
      sameNudgeBase(
        withClip({ ...clip, fade_in_curve: "equal_power" }),
        origin,
        field,
      ),
    ).toBe(false);
  });
});

describe("a pending edge as a draft preview", () => {
  const retimed = (
    id: string,
    over: Partial<PendingEditView>,
  ): ProjectView => ({
    ...project,
    pending_edits: project.pending_edits.map((e) =>
      e.id === id ? { ...e, ...over } : e,
    ),
  });

  it("previews as a draft, and trim still does not", () => {
    expect(previewsAsDraft(pendingEnd)).toBe(true);
    expect(previewsAsDraft(trimIn)).toBe(false);
  });

  it("has the same base until the edit's range or placement changes or the edit goes", () => {
    expect(sameNudgeBase(project, project, pendingEnd)).toBe(true);
    expect(
      sameNudgeBase(retimed("p2", { source_end: 29 }), project, pendingEnd),
    ).toBe(true);
    for (const over of [
      { source_start: 19 },
      { source_end: 24 },
      { source_start_timeline: 19 },
      { source_end_timeline: 24 },
      { timeline_start: 19 },
      { timeline_end: 24 },
    ])
      expect(sameNudgeBase(retimed("p1", over), project, pendingEnd)).toBe(
        false,
      );
    expect(
      sameNudgeBase(
        { ...project, pending_edits: [at(project.pending_edits, 1)] },
        project,
        pendingEnd,
      ),
    ).toBe(false);
  });

  it("applies over an unchanged base and leaves a changed one as it is", () => {
    expect(withNudgeIfUnchanged(project, project, pendingEnd, 24.1)).toEqual(
      withNudge(project, pendingEnd, 24.1),
    );
    const peer = retimed("p1", { source_start: 19, source_start_timeline: 19 });
    expect(withNudgeIfUnchanged(peer, project, pendingEnd, 24.1)).toBe(peer);
  });

  it("puts back only the nudged edge, keeping every other change", () => {
    const moved = withNudge(project, pendingEnd, 24.05);
    expect(withNudgeReverted(moved, project, pendingEnd)).toEqual(project);
    const other = withNudge(moved, { ...pendingEnd, edge: "start" }, 20.5);
    const back = first(
      withNudgeReverted(other, project, pendingEnd).pending_edits,
    );
    expect([back.source_start, back.source_end, back.timeline_spans]).toEqual([
      20.5,
      23.95,
      [{ start: 20.5, end: 23.95 }],
    ]);
    const gone = {
      ...project,
      pending_edits: [at(project.pending_edits, 1)],
    };
    expect(withNudgeReverted(gone, project, pendingEnd)).toBe(gone);
    expect(withNudgeReverted(moved, gone, pendingEnd)).toBe(moved);
  });
});

describe("the pending preview and the saved-range patch agree", () => {
  const start: NudgeField = { ...pendingEnd, edge: "start" };
  it.each([
    [pendingEnd, 24.05, undefined, 24.05],
    [pendingEnd, 23.5, undefined, 23.5],
    [start, 20.5, 20.5, undefined],
    [start, 19.5, 19.5, undefined],
  ])("%j at %d", (field, value, from, to) => {
    expect(patchPendingEdit(project, "p1", from, to)).toEqual(
      withNudge(project, field, value),
    );
  });
});

it.each([2, -2])(
  "stops a held trim at the edited playhead with timing delta %s",
  (deltaSec) => {
    const timed = clipRow({
      id: "timed",
      track_id: "host",
      source_start: 0,
      source_end: 10,
      timeline_start: 0,
      timeline_end: 10 + deltaSec,
      timing: {
        method: "test",
        micro_fade_ms: 5,
        steps: [{ at: 5, delta_sec: deltaSec }],
      },
    });
    const project = minimalProject({
      tracks: [sampleTrack({ id: "host", duration_sec: 10 })],
      clips: { tracks: { host: [timed] }, clip_count: 1 },
    });
    const field = {
      kind: "trim",
      trackId: "host",
      clipId: "timed",
      edge: "out",
    } as const;
    const axis = nudgeAxis(project, field)!;
    const playhead = 9.5 + deltaSec;
    const boundaries = softBoundaries(project, axis.mover!, playhead);
    const next = nudgeStep(axis, boundaries, 10, -1, true);
    expect(next.value).toBe(9.5);
    expect(next.stop?.kind).toBe("boundary");
    expect(
      withNudge(project, field, next.value).clips.tracks.host?.[0]
        ?.timeline_end,
    ).toBe(playhead);
  },
);

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { at, first } from "../test/at";
import {
  type ContractClip,
  type ContractSource,
  type ContractTrack,
  contractClipRow,
  contractTrack,
} from "../test/contractProject";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import { SRC_ROOT } from "../test/sourceFiles";
import type { ClipRow, ProjectView } from "../types/project";
import type { EditMode, TrimEdge } from "./clipEdgePreview";
import {
  assertTrimWithinTimeline,
  laneRipple,
  patchClipTrim,
  rippleMoves,
  rippleTrimOf,
  trimDraft,
} from "./ripplePreview";
import { rippleTrackIds } from "./rippleScope";

type Contract = {
  scope_cases: {
    name: string;
    tracks: { id: string; role: string; muted?: boolean }[];
    clips?: Record<string, [string, number, number, string?][]>;
    edited: string[];
    scope: string[];
  }[];
  trim_tracks: ContractTrack[];
  trim_sources: ContractSource[];
  trim_cases: ({
    name: string;
    clips: Record<string, ContractClip[]>;
    trim: {
      clip_id: string;
      edge: TrimEdge;
      source_sec: number;
      mode: EditMode;
    };
    clip_ids?: Record<string, string[]>;
    source_ids?: Record<string, (string | null)[]>;
  } & (
    | { error: string }
    | {
        error?: never;
        lanes: Record<string, [number, number, number, number][]>;
        arrows: Record<string, [number, number][]>;
        cuts: Record<string, [number, number]>;
      }
  ))[];
};

const CONTRACT = JSON.parse(
  readFileSync(join(SRC_ROOT, "../../../contracts/ripple-scope.json"), "utf8"),
) as Contract;

function caseProject(c: Contract["trim_cases"][number]): ProjectView {
  const lanes: Record<string, ClipRow[]> = {};
  for (const [trackId, rows] of Object.entries(c.clips)) {
    const track = CONTRACT.trim_tracks.find((t) => t.id === trackId)!;
    lanes[trackId] = rows
      .map((row) => contractClipRow(track, CONTRACT.trim_sources, row))
      .sort((a, b) => a.timeline_start - b.timeline_start);
  }
  return minimalProject({
    tracks: CONTRACT.trim_tracks.map(contractTrack),
    clips: {
      tracks: lanes,
      clip_count: Object.values(lanes).flat().length,
    },
  });
}

const near = (rows: number[][]) =>
  rows.map((row) => row.map((v) => expect.closeTo(v, 9)));

describe("ripple scope matches ripple_track_ids (contracts/ripple-scope.json)", () => {
  it.each(CONTRACT.scope_cases)(
    "$name",
    ({ tracks, clips = {}, edited, scope }) => {
      const lanes = Object.entries(clips).map(([trackId, rows]) => [
        trackId,
        rows.map(([id, start, end, source]) =>
          clipRow({
            id,
            track_id: trackId,
            source_id: source ?? null,
            timeline_start: start,
            timeline_end: end,
          }),
        ),
      ]);
      const project = {
        tracks: tracks.map((t) =>
          sampleTrack({ ...t, has_source_audio: true }),
        ),
        clips: { tracks: Object.fromEntries(lanes) },
      };
      expect(rippleTrackIds(project, edited)).toEqual(scope);
    },
  );
});

describe("a trim preview matches what the trim saves (contracts/ripple-scope.json)", () => {
  it.each(CONTRACT.trim_cases)("$name", (c) => {
    const project = caseProject(c);
    const { clip_id, edge, source_sec, mode } = c.trim;
    const trackId = Object.keys(c.clips).find((id) =>
      c.clips[id]?.some(([cid]) => cid === clip_id),
    )!;
    const lane = project.clips.tracks[trackId];
    if (!lane) throw new Error(`Missing lane ${trackId}`);
    const clip = lane.find((r) => r.id === clip_id)!;

    if (c.error !== undefined) {
      const before = structuredClone(project);
      expect(() =>
        trimDraft(project, trackId, clip_id, edge, source_sec, mode),
      ).toThrow(
        "This trim would move a following clip before the timeline starts. Try a smaller trim.",
      );
      expect(project).toEqual(before);
      return;
    }
    const drafted = trimDraft(
      project,
      trackId,
      clip_id,
      edge,
      source_sec,
      mode,
    );
    for (const [id, rows] of Object.entries(c.lanes)) {
      const draftedLane = drafted.clips.tracks[id];
      if (!draftedLane) throw new Error(`Missing drafted lane ${id}`);
      expect(
        draftedLane.map((r) => [
          r.timeline_start,
          r.timeline_end,
          r.source_start,
          r.source_end,
        ]),
        id,
      ).toEqual(near(rows));
    }
    for (const [id, ids] of Object.entries(c.clip_ids ?? {})) {
      const rows = drafted.clips.tracks[id];
      if (!rows) throw new Error(`Missing drafted rows ${id}`);
      expect(
        rows.map((row) => row.id),
        id,
      ).toEqual(ids);
      expect(
        rows.map((row) => row.source_id),
        id,
      ).toEqual(c.source_ids?.[id]);
    }

    const trimmed =
      edge === "in"
        ? { edge, sourceStart: source_sec, sourceEnd: clip.source_end }
        : { edge, sourceStart: clip.source_start, sourceEnd: source_sec };
    const trim = rippleTrimOf(clip, trimmed, mode);
    const scope = rippleTrackIds(project, [trackId]);
    for (const track of project.tracks) {
      const lane = project.clips.tracks[track.id] ?? [];
      const ripple = trim ? laneRipple(trim, track, lane, scope) : null;
      const arrows = rippleMoves(lane, ripple).map((m) => [m.fromSec, m.toSec]);
      expect(arrows, track.id).toEqual(near(c.arrows[track.id] ?? []));
      const cut = ripple?.cut ? [ripple.cut.start, ripple.cut.end] : null;
      const expectedCut = c.cuts[track.id];
      expect(cut, track.id).toEqual(
        expectedCut ? first(near([expectedCut])) : null,
      );
      // Each arrow lands where the saved trim puts a clip.
      const starts = c.lanes[track.id]?.map(([start]) => start) ?? [];
      for (const pair of arrows) {
        const to = at(pair, 1);
        expect(
          starts.some((s) => Math.abs(s - to) < 1e-9),
          track.id,
        ).toBe(true);
      }
    }
  });
});

describe("ripple preview on a multi-track project (#1135)", () => {
  const host = sampleTrack({ id: "host" });
  const guest = sampleTrack({ id: "guest" });
  const music = sampleTrack({ id: "music", role: "music" });
  const row = (id: string, trackId: string, start: number, end: number) =>
    clipRow({
      id,
      track_id: trackId,
      timeline_start: start,
      timeline_end: end,
      source_start: start,
      source_end: end,
    });
  const lanes = {
    host: [
      row("a", "host", 0, 10),
      row("b", "host", 10, 20),
      row("c", "host", 25, 30),
    ],
    guest: [row("g1", "guest", 0, 18), row("g2", "guest", 22, 30)],
    music: [row("m", "music", 0, 30)],
  };
  const scope = rippleTrackIds(
    { tracks: [host, guest, music], clips: { tracks: lanes } },
    ["host"],
  );

  it("shortening a clip's end moves every dialogue lane's later clips by the same amount", () => {
    const trim = rippleTrimOf(
      first(lanes.host),
      { edge: "out", sourceStart: 0, sourceEnd: 8 },
      "ripple",
    );
    expect(trim).toEqual({
      clipId: "a",
      trackId: "host",
      edge: "out",
      startSec: 0,
      endSec: 10,
      deltaSec: -2,
    });
    const moves = (track: typeof host, lane: ClipRow[]) =>
      rippleMoves(lane, laneRipple(trim!, track, lane, scope));
    expect(moves(host, lanes.host)).toEqual([
      { key: "b", fromSec: 10, toSec: 8 },
      { key: "c", fromSec: 25, toSec: 23 },
    ]);
    expect(moves(guest, lanes.guest)).toEqual([
      { key: "g1:tail", fromSec: 10, toSec: 8 },
      { key: "g2", fromSec: 22, toSec: 20 },
    ]);
    expect(moves(music, lanes.music)).toEqual([]);
    expect(laneRipple(trim!, guest, lanes.guest, scope)?.cut).toEqual({
      start: 8,
      end: 10,
    });
    expect(laneRipple(trim!, host, lanes.host, scope)?.cut).toBeNull();
  });

  it("lengthening a start opens the same time on the other lanes", () => {
    const trim = rippleTrimOf(
      { ...at(lanes.host, 2), source_start: 30, source_end: 35 },
      { edge: "in", sourceStart: 27, sourceEnd: 35 },
      "ripple",
    );
    const ripple = laneRipple(trim!, guest, lanes.guest, scope);
    expect(ripple).toEqual({
      kind: "splice",
      fromSec: 25,
      deltaSec: 3,
      cut: null,
    });
    expect(rippleMoves(lanes.guest, ripple)).toEqual([
      { key: "g2:tail", fromSec: 25, toSec: 28 },
    ]);
  });

  it("a gap trim moves nothing downstream", () => {
    expect(
      rippleTrimOf(
        first(lanes.host),
        { edge: "out", sourceStart: 0, sourceEnd: 8 },
        "gap",
      ),
    ).toBeNull();
    expect(rippleMoves(lanes.guest, null)).toEqual([]);
  });

  it("moves nothing for a trim back to where it started", () => {
    expect(
      rippleTrimOf(
        at(lanes.host, 1),
        { edge: "out", sourceStart: 10, sourceEnd: 20 },
        "ripple",
      ),
    ).toBeNull();
  });

  it("keeps the follower source and audio metadata while translating it", () => {
    const anchor = row("anchor", "host", 0, 10);
    const follower = clipRow({
      id: "follower",
      track_id: "host",
      timeline_start: 9.9996,
      timeline_end: 19.9996,
      source_start: 9.9996,
      source_end: 19.9996,
      source_id: "take-2",
      fade_in_ms: 17,
      fade_out_ms: 23,
      join_in_mode: "crossfade",
      mute_regions: [{ start_s: 11, end_s: 12, fade_out_ms: 2, fade_in_ms: 4 }],
    });
    const project = minimalProject({
      tracks: [host, guest],
      clips: { tracks: { host: [anchor, follower], guest: [] }, clip_count: 2 },
    });

    const drafted = trimDraft(project, "host", "anchor", "out", 9.97, "ripple");
    const hostClips = drafted.clips.tracks.host;
    if (!hostClips) throw new Error("Missing drafted host clips");
    const moved = hostClips.find((clip) => clip.id === "follower");

    expect(moved).toMatchObject({
      id: "follower",
      timeline_start: 9.9696,
      timeline_end: 19.9696,
      source_start: 9.9996,
      source_end: 19.9996,
      source_id: "take-2",
      fade_in_ms: 17,
      fade_out_ms: 23,
      join_in_mode: "crossfade",
      mute_regions: [{ start_s: 11, end_s: 12, fade_out_ms: 2, fade_in_ms: 4 }],
    });
  });

  it("draws no zero-length clip where another lane's clip starts a float rounding before the removed span", () => {
    const noisy = 8 - 8.9e-16;
    const project = minimalProject({
      tracks: [host, guest],
      clips: {
        tracks: {
          host: [row("a", "host", 0, 10)],
          guest: [
            clipRow({
              id: "g",
              track_id: "guest",
              timeline_start: noisy,
              timeline_end: 20,
              source_start: noisy,
              source_end: 20,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    const drafted = trimDraft(project, "host", "a", "out", 8, "ripple");
    const guestClips = drafted.clips.tracks.guest;
    if (!guestClips) throw new Error("Missing drafted guest clips");
    expect(
      guestClips.map((c) => [
        c.id,
        c.timeline_start,
        c.timeline_end,
        c.source_start,
        c.source_end,
      ]),
    ).toEqual([
      [
        "g",
        expect.closeTo(8, 9),
        expect.closeTo(18, 9),
        expect.closeTo(10, 9),
        expect.closeTo(20, 9),
      ],
    ]);
  });
  it("leaves a clip that abuts a moving peer alone: the server removes and opens time only on lanes without a peer", () => {
    // The peer starts 0.9 ms after the trimmed edge, so the clip before it ends
    // a hair past where the cut would begin.
    const project = minimalProject({
      tracks: [host, guest],
      clips: {
        tracks: {
          host: [row("a", "host", 10, 20)],
          guest: [
            row("g0", "guest", 4, 10.0009),
            row("g1", "guest", 10.0009, 20),
          ],
        },
        clip_count: 3,
      },
    });
    const drafted = trimDraft(project, "host", "a", "in", 12, "ripple");
    const guestClips = drafted.clips.tracks.guest;
    if (!guestClips) throw new Error("Missing drafted guest clips");
    expect(
      guestClips.map((c) => [
        c.id,
        c.timeline_start,
        c.timeline_end,
        c.source_start,
        c.source_end,
      ]),
    ).toEqual([
      ["g0", 4, 10.0009, 4, 10.0009],
      ["g1", 10.0009, 18, 12.0009, 20],
    ]);
  });
});

it.each([
  {
    name: "remove after an insertion",
    delta: 2,
    edge: 10,
    target: 8,
    expected: [
      [0, 6, 0, 8, [2]],
      [8, 10, 8, 10, []],
    ],
  },
  {
    name: "remove within a hole",
    delta: 2,
    edge: 6.5,
    target: 5.5,
    expected: [
      [0, 5, 0, 5, []],
      [5, 10, 6, 11, []],
    ],
  },
  {
    name: "remove across a skip",
    delta: -2,
    edge: 6,
    target: 4,
    expected: [
      [0, 4, 0, 4, []],
      [8, 10, 4, 6, []],
    ],
  },
  {
    name: "insert within a hole",
    delta: 2,
    edge: 6,
    target: 7,
    expected: [
      [0, 5, 0, 5, []],
      [5, 10, 8, 13, []],
    ],
  },
])(
  "keeps saved timed peer geometry when a ripple must $name",
  ({ delta, edge, target, expected }) => {
    const project = minimalProject({
      tracks: [
        sampleTrack({ id: "host", role: "dialogue" }),
        sampleTrack({ id: "peer", role: "dialogue" }),
      ],
      clips: {
        clip_count: 2,
        tracks: {
          host: [
            clipRow({
              id: "a",
              track_id: "host",
              source_start: 0,
              source_end: edge,
              timeline_start: 0,
              timeline_end: edge,
            }),
          ],
          peer: [
            clipRow({
              id: "b",
              track_id: "peer",
              source_start: 0,
              source_end: 10,
              timeline_start: 0,
              timeline_end: 10 + delta,
              timing_steps: 1,
              timing_summary: "1 correction",
              timing: {
                method: "bleed_lag",
                micro_fade_ms: 0,
                steps: [{ at: 5, delta_sec: delta }],
              },
            }),
          ],
        },
      },
    });
    const draft = trimDraft(project, "host", "a", "out", target, "ripple");
    const peers = draft.clips.tracks.peer;
    if (!peers) throw new Error("Missing peer clips");
    expect(
      peers.map((c) => [
        c.source_start,
        c.source_end,
        c.timeline_start,
        c.timeline_end,
        c.timing?.steps.map((s) => s.delta_sec) ?? [],
      ]),
    ).toEqual(expected);
    expect(peers.map((c) => c.timing_summary)).toEqual(
      expected.map((row) =>
        (row[4] as number[]).length ? "1 correction" : undefined,
      ),
    );
  },
);

describe("assertTrimWithinTimeline", () => {
  const host = sampleTrack({ id: "host" });
  const guest = sampleTrack({ id: "guest" });
  const row = (id: string, trackId: string, start: number, end: number) =>
    clipRow({
      id,
      track_id: trackId,
      timeline_start: start,
      timeline_end: end,
      source_start: start,
      source_end: end,
    });

  it("throws the same error as trimDraft when a following clip would move before timeline zero", () => {
    const project = minimalProject({
      tracks: [host, guest],
      clips: {
        tracks: {
          host: [row("h1", "host", 0, 10), row("h2", "host", 1, 12)],
          guest: [row("g1", "guest", 2, 15)],
        },
        clip_count: 3,
      },
    });
    let expectedError = "";
    try {
      trimDraft(project, "host", "h1", "out", 6, "ripple");
    } catch (error) {
      expectedError = error instanceof Error ? error.message : String(error);
    }
    expect(expectedError).toMatch(/before the timeline starts/);
    expect(() =>
      assertTrimWithinTimeline(project, "host", "h1", "out", 6, "ripple"),
    ).toThrowError(expectedError);
  });

  it("throws when a peer lane has a moving peer whose following clip would move before zero", () => {
    const project = minimalProject({
      tracks: [host, guest],
      clips: {
        tracks: {
          host: [row("h1", "host", 0, 10)],
          guest: [
            { ...row("g1", "guest", 0, 10), source_id: "rec-g1" },
            { ...row("g2", "guest", 1, 12), source_id: "rec-g2" },
          ],
        },
        clip_count: 3,
      },
    });
    let expectedError = "";
    try {
      trimDraft(project, "host", "h1", "out", 6, "ripple");
    } catch (error) {
      expectedError = error instanceof Error ? error.message : String(error);
    }
    expect(expectedError).toMatch(/before the timeline starts/);
    expect(() =>
      assertTrimWithinTimeline(project, "host", "h1", "out", 6, "ripple"),
    ).toThrowError(expectedError);
  });

  it("passes on valid ripple trims, gap trims, and positive-delta trims", () => {
    const project = minimalProject({
      tracks: [host, guest],
      clips: {
        tracks: {
          host: [row("h1", "host", 0, 10), row("h2", "host", 12, 20)],
          guest: [row("g1", "guest", 10, 20)],
        },
        clip_count: 3,
      },
    });
    expect(() =>
      assertTrimWithinTimeline(project, "host", "h1", "out", 6, "ripple"),
    ).not.toThrow();
    expect(() =>
      assertTrimWithinTimeline(project, "host", "h1", "out", 12, "ripple"),
    ).not.toThrow();
    expect(() =>
      assertTrimWithinTimeline(project, "host", "h1", "out", 6, "gap"),
    ).not.toThrow();
  });
});

describe("patchClipTrim on large timelines", () => {
  const host = sampleTrack({ id: "host" });
  const guest = sampleTrack({ id: "guest" });
  it("updates timeline_duration_sec across 15,000 clips without stack overflow", () => {
    const makeLane = (trackId: string, count: number) =>
      Array.from({ length: count }, (_, i) =>
        clipRow({
          id: `${trackId}-${i}`,
          track_id: trackId,
          source_start: i * 10,
          source_end: i * 10 + 8,
          timeline_start: i * 10,
          timeline_end: i * 10 + 8,
          source_duration_sec: 100_000,
        }),
      );
    const project = minimalProject({
      tracks: [host, guest],
      clips: {
        tracks: {
          host: makeLane("host", 7500),
          guest: makeLane("guest", 7500),
        },
        clip_count: 15000,
      },
      timeline_duration_sec: 74998,
    });
    const patched = patchClipTrim(project, "host-0", "out", 6, "ripple");
    expect(patched.timeline_duration_sec).toBeCloseTo(74996, 6);
  });
});

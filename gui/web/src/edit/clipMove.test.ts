import { describe, expect, it } from "vitest";
import type { ClipRow, TrackView } from "../types/project";
import {
  computeClipMoves,
  IDLE_LANE_PREVIEW,
  laneMovePreview,
  laneMovePreviewsByTrack,
  movesDifferFromClips,
  patchClipsMove,
  snapMoveDeltaSec,
  waveformTicksToTimeline,
} from "./clipMove";

function clip(id: string, trackId: string, start: number, dur = 2): ClipRow {
  return {
    id,
    track_id: trackId,
    source_start: 0,
    source_end: dur,
    timeline_start: start,
    timeline_end: start + dur,
    fade_in_ms: 0,
    fade_out_ms: 0,
    join_in_mode: "fade",
    source_id: null,
    source_duration_sec: null,
    recording_key: null,
  };
}

const tracks: TrackView[] = [
  {
    id: "host",
    label: "Host",
    role: "dialogue",
    speaker: null,
    gain_db: 0,
    muted: false,
    duration_sec: 40,
    fx_count: 0,
    stem_is_fresh: true,
    media_path: "raw/host.wav",
  },
  {
    id: "guest",
    label: "Guest",
    role: "dialogue",
    speaker: null,
    gain_db: 0,
    muted: false,
    duration_sec: 40,
    fx_count: 0,
    stem_is_fresh: true,
    media_path: "raw/guest.wav",
  },
  {
    id: "bed",
    label: "Bed",
    role: "music",
    speaker: null,
    gain_db: 0,
    muted: false,
    duration_sec: 40,
    fx_count: 0,
    stem_is_fresh: true,
    media_path: "raw/bed.wav",
  },
];

describe("computeClipMoves", () => {
  const clips = [
    clip("c1", "host", 0),
    clip("c2", "host", 5),
    clip("g1", "guest", 1),
  ];
  const trackIds = tracks.map((t) => t.id);

  it("shifts a rigid group on the same track", () => {
    const moves = computeClipMoves({
      clips,
      trackIds,
      movingIds: ["c1", "c2"],
      anchorId: "c1",
      destTrackId: "host",
      deltaSec: 2,
    });
    expect(moves).toEqual([
      { clip_id: "c1", timeline_start: 2, track_id: "host" },
      { clip_id: "c2", timeline_start: 7, track_id: "host" },
    ]);
  });

  it("applies lane-index delta for an inter-track group", () => {
    const moves = computeClipMoves({
      clips,
      trackIds,
      movingIds: ["c1", "g1"],
      anchorId: "c1",
      destTrackId: "guest",
      deltaSec: 0.5,
    });
    expect(moves).toEqual([
      { clip_id: "c1", timeline_start: 0.5, track_id: "guest" },
      { clip_id: "g1", timeline_start: 1.5, track_id: "bed" },
    ]);
  });

  it("clamps lane delta to the last track", () => {
    const moves = computeClipMoves({
      clips,
      trackIds,
      movingIds: ["g1"],
      anchorId: "g1",
      destTrackId: "bed",
      deltaSec: 0,
    });
    expect(moves[0]?.track_id).toBe("bed");
    const over = computeClipMoves({
      clips,
      trackIds,
      movingIds: ["c1", "g1"],
      anchorId: "g1",
      destTrackId: "bed",
      deltaSec: 0,
    });
    expect(over.find((m) => m.clip_id === "c1")?.track_id).toBe("guest");
    expect(over.find((m) => m.clip_id === "g1")?.track_id).toBe("bed");
  });

  it("clamps timeline_start at 0", () => {
    const moves = computeClipMoves({
      clips,
      trackIds,
      movingIds: ["c1"],
      anchorId: "c1",
      destTrackId: "host",
      deltaSec: -10,
    });
    expect(moves[0]?.timeline_start).toBe(0);
  });

  it("replaces an unselected anchor with a one-clip set", () => {
    const moves = computeClipMoves({
      clips,
      trackIds,
      movingIds: ["c2"],
      anchorId: "c1",
      destTrackId: "guest",
      deltaSec: 1,
    });
    expect(moves).toEqual([
      { clip_id: "c1", timeline_start: 1, track_id: "guest" },
    ]);
  });
});

describe("a dragged group", () => {
  const move = (
    clips: ClipRow[],
    anchorId: string,
    destTrackId: string,
    deltaSec: number,
  ) =>
    computeClipMoves({
      clips,
      trackIds: ["host", "guest"],
      movingIds: clips.map((c) => c.id),
      anchorId,
      destTrackId,
      deltaSec,
    }).map((m) => [m.track_id, m.timeline_start]);

  it("stops when its first clip reaches the start of the show", () => {
    const clips = [clip("a", "host", 2), clip("b", "host", 10)];
    expect(move(clips, "b", "host", -7)).toEqual([
      ["host", 0],
      ["host", 8],
    ]);
  });

  it("stops at the last lane, so two people stay on two lanes", () => {
    const clips = [clip("a", "host", 2), clip("b", "guest", 2)];
    expect(move(clips, "a", "guest", 1)).toEqual([
      ["host", 3],
      ["guest", 3],
    ]);
  });
});

describe("snapMoveDeltaSec", () => {
  it("snaps clip start to a nearby tick", () => {
    const delta = snapMoveDeltaSec({
      anchorStart: 1,
      anchorEnd: 3,
      deltaSec: 0.04,
      ticks: [1.05],
      zoomPxPerSec: 100,
    });
    expect(1 + delta).toBeCloseTo(1.05, 5);
  });

  it("prefers snapping the clip end when that is closer", () => {
    const delta = snapMoveDeltaSec({
      anchorStart: 0,
      anchorEnd: 2,
      deltaSec: 0.04,
      ticks: [2.05],
      zoomPxPerSec: 100,
    });
    expect(2 + delta).toBeCloseTo(2.05, 5);
  });

  it("snaps dynamically against playheadSec and extraTicks alongside pre-sorted ticks", () => {
    const delta = snapMoveDeltaSec({
      anchorStart: 1,
      anchorEnd: 3,
      deltaSec: 0.04,
      ticks: [10],
      playheadSec: 1.05,
      extraTicks: [20],
      zoomPxPerSec: 100,
    });
    expect(1 + delta).toBeCloseTo(1.05, 5);
  });
});

describe("patchClipsMove / laneMovePreview", () => {
  it("reindexes clips onto the destination track", () => {
    const project = {
      timeline_duration_sec: 10,
      tracks,
      clips: {
        clip_count: 2,
        tracks: {
          host: [clip("c1", "host", 0)],
          guest: [clip("g1", "guest", 1)],
          bed: [],
        },
      },
    };
    const next = patchClipsMove(project, [
      { clip_id: "c1", timeline_start: 3, track_id: "guest" },
    ]);
    expect(next.clips.tracks.host).toEqual([]);
    expect(next.clips.tracks.guest?.map((c) => c.id)).toEqual(["g1", "c1"]);
    expect(next.clips.tracks.guest?.[1]?.timeline_start).toBe(3);
    expect(next.clips.tracks.guest?.[1]?.origin_track_id).toBe("host");
    expect(next.timeline_duration_sec).toBe(5);
  });

  it("hides origin clips and emits dest-lane ghosts", () => {
    const all = [clip("c1", "host", 0), clip("g1", "guest", 1)];
    const preview = laneMovePreview({
      trackId: "guest",
      laneClips: [all[1]!],
      allClips: all,
      tracks,
      placements: [{ clip_id: "c1", timeline_start: 4, track_id: "guest" }],
    });
    expect(preview.ghosts).toHaveLength(1);
    expect(preview.ghosts[0]?.clip.timeline_start).toBe(4);
    // The ghost draws its origin lane's media from the destination lane.
    expect(preview.ghosts[0]?.clip.origin_track_id).toBe("host");
    expect(preview.ghosts[0]?.clip.track_id).toBe("guest");
    const origin = laneMovePreview({
      trackId: "host",
      laneClips: [all[0]!],
      allClips: all,
      tracks,
      placements: [{ clip_id: "c1", timeline_start: 4, track_id: "guest" }],
    });
    expect([...origin.hideIds]).toEqual(["c1"]);
  });

  it("returns the same empty preview while idle", () => {
    const all = [clip("c1", "host", 0)];
    const idle = (placements: null | []) =>
      laneMovePreview({
        trackId: "host",
        laneClips: all,
        allClips: all,
        tracks,
        placements,
      });
    const a = idle(null);
    const b = idle([]);
    expect(b.previewStartById).toBe(a.previewStartById);
    expect(b.hideIds).toBe(a.hideIds);
    expect(b.ghosts).toBe(a.ghosts);
    expect(a.ghosts).toHaveLength(0);
    expect(a.hideIds.size).toBe(0);
    expect(Object.keys(a.previewStartById)).toHaveLength(0);
  });

  it("returns IDLE_LANE_PREVIEW for unaffected tracks during another track drag", () => {
    const all = [
      clip("c1", "host", 0),
      clip("g1", "guest", 1),
      clip("b1", "bed", 2),
    ];
    const placements = [{ clip_id: "c1", timeline_start: 4, track_id: "host" }];
    const guest = laneMovePreview({
      trackId: "guest",
      laneClips: [all[1]!],
      allClips: all,
      tracks,
      placements,
    });
    const bed = laneMovePreview({
      trackId: "bed",
      laneClips: [all[2]!],
      allClips: all,
      tracks,
      placements,
    });
    expect(guest).toBe(IDLE_LANE_PREVIEW);
    expect(bed).toBe(IDLE_LANE_PREVIEW);

    const byTrack = laneMovePreviewsByTrack({
      allClips: all,
      tracks,
      placements,
    });
    expect(byTrack.host?.previewStartById).toEqual({ c1: 4 });
    expect(byTrack.guest).toBeUndefined();
    expect(byTrack.bed).toBeUndefined();
  });

  it("reports no-op moves", () => {
    const clips = [clip("c1", "host", 2)];
    expect(
      movesDifferFromClips(
        clips,
        [{ clip_id: "c1", timeline_start: 2, track_id: "host" }],
        40,
      ),
    ).toBe(false);
    expect(
      movesDifferFromClips(
        clips,
        [{ clip_id: "c1", timeline_start: 2.5, track_id: "host" }],
        40,
      ),
    ).toBe(true);
  });

  it("measures a no-op move in pixels at the current zoom", () => {
    const clips = [clip("c1", "host", 2)];
    const nudge = [
      { clip_id: "c1", timeline_start: 2.00005, track_id: "host" },
    ];
    // 50 µs: 0.002 px at 40 px/s (no move), 0.6 px at 12,000 px/s (a move).
    expect(movesDifferFromClips(clips, nudge, 40)).toBe(false);
    expect(movesDifferFromClips(clips, nudge, 12000)).toBe(true);
    // At 0.05 px/s, 0.5 px is 10 s: a snapped 3 s move must still commit.
    const snapped = [{ clip_id: "c1", timeline_start: 5, track_id: "host" }];
    expect(movesDifferFromClips(clips, snapped, 0.05)).toBe(true);
    // Sub-0.1 ms noise is still no move at any zoom that coarse.
    const noise = [
      { clip_id: "c1", timeline_start: 2.00001, track_id: "host" },
    ];
    expect(movesDifferFromClips(clips, noise, 0.05)).toBe(false);
  });

  it("converts waveform ticks into timeline seconds", () => {
    expect(waveformTicksToTimeline(clip("c1", "host", 5, 2), [0.5, 1])).toEqual(
      [5.5, 6],
    );
  });
});

describe("trackIdFromPoint", () => {
  it("reads data-track-id from the element under the cursor", async () => {
    const { trackIdFromPoint } = await import("./clipMove");
    const lane = document.createElement("div");
    lane.setAttribute("data-track-id", "guest");
    const inner = document.createElement("span");
    lane.appendChild(inner);
    document.body.appendChild(lane);
    document.elementFromPoint = () => inner;
    expect(trackIdFromPoint(10, 10)).toBe("guest");
    lane.remove();
  });
});

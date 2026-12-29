import { describe, expect, it } from "vitest";
import { minimalProject, sampleTrack } from "../test/fixtures";
import type { ClipRow } from "../types/project";
import { anchoredPlayheadAfterProject } from "./playheadAnchor";

function clip(overrides: Partial<ClipRow> = {}): ClipRow {
  return {
    id: "c1",
    track_id: "host",
    source_start: 0,
    source_end: 60,
    timeline_start: 0,
    timeline_end: 60,
    fade_in_ms: 0,
    fade_out_ms: 0,
    join_in_mode: "fade",
    source_id: "src-host",
    source_duration_sec: 60,
    recording_key: "rk-host",
    ...overrides,
  };
}

describe("anchoredPlayheadAfterProject", () => {
  it("returns null when prev or next is null, playheadSec <= 0, or clip geometry is unchanged", () => {
    const base = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      clips: { tracks: { host: [clip()] }, clip_count: 1 },
    });
    expect(anchoredPlayheadAfterProject(null, base, 20)).toBeNull();
    expect(anchoredPlayheadAfterProject(base, null, 20)).toBeNull();
    expect(anchoredPlayheadAfterProject(base, base, 20)).toBeNull();
    expect(
      anchoredPlayheadAfterProject(base, structuredClone(base), 20),
    ).toBeNull();

    const cut = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 55,
      clips: {
        tracks: {
          host: [
            clip({ id: "c1-a", source_end: 5, timeline_end: 5 }),
            clip({
              id: "c1-b",
              source_start: 10,
              source_end: 60,
              timeline_start: 5,
              timeline_end: 55,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    expect(anchoredPlayheadAfterProject(base, cut, 0)).toBeNull();
    expect(anchoredPlayheadAfterProject(base, cut, -1)).toBeNull();
  });

  it("shifts playhead left by exact upstream ripple cut duration", () => {
    const prev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: { tracks: { host: [clip()] }, clip_count: 1 },
    });
    // Cut [5, 10] -> 5 s removed upstream of playhead at 25 s.
    const next = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 55,
      clips: {
        tracks: {
          host: [
            clip({ id: "c1-a", source_end: 5, timeline_end: 5 }),
            clip({
              id: "c1-b",
              source_start: 10,
              source_end: 60,
              timeline_start: 5,
              timeline_end: 55,
            }),
          ],
        },
        clip_count: 2,
      },
    });

    expect(anchoredPlayheadAfterProject(prev, next, 25)).toBe(20);
    // Downstream of playhead (playhead at 3 s) stays put -> null (no spurious seek).
    expect(anchoredPlayheadAfterProject(prev, next, 3)).toBeNull();
  });

  it("keeps the exact moment when a clip splits without shifting, and follows when split shifts", () => {
    const prev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: { tracks: { host: [clip()] }, clip_count: 1 },
    });
    const splitOnly = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            clip({ id: "c1-a", source_end: 10, timeline_end: 10 }),
            clip({
              id: "c1-b",
              source_start: 10,
              source_end: 60,
              timeline_start: 10,
              timeline_end: 60,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    expect(anchoredPlayheadAfterProject(prev, splitOnly, 25)).toBeNull();

    const splitShifted = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 63,
      clips: {
        tracks: {
          host: [
            clip({ id: "c1-a", source_end: 10, timeline_end: 10 }),
            clip({
              id: "c1-b",
              source_start: 10,
              source_end: 60,
              timeline_start: 13,
              timeline_end: 63,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    expect(anchoredPlayheadAfterProject(prev, splitShifted, 25)).toBe(28);
  });

  it("lands on the cut join point when playhead was inside the deleted span", () => {
    const prev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: { tracks: { host: [clip()] }, clip_count: 1 },
    });
    const middleCut = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 55,
      clips: {
        tracks: {
          host: [
            clip({ id: "c1-a", source_end: 5, timeline_end: 5 }),
            clip({
              id: "c1-b",
              source_start: 10,
              source_end: 60,
              timeline_start: 5,
              timeline_end: 55,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    expect(anchoredPlayheadAfterProject(prev, middleCut, 7.5)).toBe(5);

    const startCut = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 55,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1-b",
              source_start: 5,
              source_end: 60,
              timeline_start: 0,
              timeline_end: 55,
            }),
          ],
        },
        clip_count: 1,
      },
    });
    expect(anchoredPlayheadAfterProject(prev, startCut, 3)).toBe(0);
  });

  it("preserves offset into a gap after a surviving clip", () => {
    const prev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 30,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1",
              source_start: 0,
              source_end: 10,
              timeline_start: 0,
              timeline_end: 10,
            }),
            clip({
              id: "c2",
              source_start: 10,
              source_end: 25,
              timeline_start: 15,
              timeline_end: 30,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    const next = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 27,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1-a",
              source_start: 0,
              source_end: 2,
              timeline_start: 0,
              timeline_end: 2,
            }),
            clip({
              id: "c1-b",
              source_start: 5,
              source_end: 10,
              timeline_start: 2,
              timeline_end: 7,
            }),
            clip({
              id: "c2",
              source_start: 10,
              source_end: 25,
              timeline_start: 12,
              timeline_end: 27,
            }),
          ],
        },
        clip_count: 3,
      },
    });
    // Playhead at 12 is 2 s after c1's end (10) -> lands at 7 + 2 = 9.
    expect(anchoredPlayheadAfterProject(prev, next, 12)).toBe(9);
  });

  describe("where only music plays", () => {
    const show = (music: ClipRow[], hostAt: number, sec: number) =>
      minimalProject({
        tracks: [
          sampleTrack({ id: "host", role: "dialogue" }),
          sampleTrack({ id: "music", role: "music" }),
        ],
        timeline_duration_sec: sec,
        clips: {
          tracks: {
            host: [
              clip({
                id: "h",
                track_id: "host",
                source_start: 0,
                source_end: 60,
                timeline_start: hostAt,
                timeline_end: hostAt + 60,
              }),
            ],
            music,
          },
          clip_count: 1 + music.length,
        },
      });
    const intro = (sourceStart: number, sourceEnd = 20) =>
      clip({
        id: "m",
        track_id: "music",
        source_id: "src-music",
        recording_key: "rk-music",
        source_start: sourceStart,
        source_end: sourceEnd,
        timeline_start: 0,
        timeline_end: sourceEnd - sourceStart,
      });

    it("stays at the same moment of an intro that lost its start", () => {
      const prev = show([intro(0)], 20, 80);
      const next = show([intro(8)], 12, 72);
      expect(anchoredPlayheadAfterProject(prev, next, 15)).toBe(7);
    });

    it("stays with the talk when only the music under it is slid", () => {
      const bed = { ...intro(0), timeline_start: 0, timeline_end: 20 };
      const prev = show([bed], 20, 80);
      const slid = { ...bed, timeline_start: 5, timeline_end: 25 };
      const next = show([slid], 20, 80);
      expect(anchoredPlayheadAfterProject(prev, next, 15)).toBeNull();
    });

    it("stays put when only what comes later changed", () => {
      const prev = show([intro(0)], 20, 80);
      const next = show([intro(0, 16)], 16, 76);
      expect(anchoredPlayheadAfterProject(prev, next, 5)).toBeNull();
    });
  });

  it("prefers dialogue tracks over music beds", () => {
    const prev = minimalProject({
      tracks: [
        sampleTrack({ id: "music", role: "music" }),
        sampleTrack({ id: "host", role: "dialogue" }),
      ],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          music: [
            clip({
              id: "m1",
              track_id: "music",
              source_id: "src-music",
              recording_key: "rk-music",
            }),
          ],
          host: [clip({ id: "h1", track_id: "host" })],
        },
        clip_count: 2,
      },
    });
    const music = prev.clips.tracks.music;
    if (!music) throw new Error("Missing music clips");
    const next = minimalProject({
      tracks: prev.tracks,
      timeline_duration_sec: 55,
      clips: {
        tracks: {
          music,
          host: [
            clip({
              id: "h1-a",
              track_id: "host",
              source_end: 5,
              timeline_end: 5,
            }),
            clip({
              id: "h1-b",
              track_id: "host",
              source_start: 10,
              source_end: 60,
              timeline_start: 5,
              timeline_end: 55,
            }),
          ],
        },
        clip_count: 3,
      },
    });

    expect(anchoredPlayheadAfterProject(prev, next, 30)).toBe(25);
  });

  it("clamps to next timeline_duration_sec when the timeline shrinks below playheadSec", () => {
    const prev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: { tracks: { host: [clip()] }, clip_count: 1 },
    });
    const next = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 12,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1",
              source_start: 0,
              source_end: 12,
              timeline_start: 0,
              timeline_end: 12,
            }),
          ],
        },
        clip_count: 1,
      },
    });
    expect(anchoredPlayheadAfterProject(prev, next, 40)).toBe(12);

    const empty = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 0,
      clips: { tracks: { host: [] }, clip_count: 0 },
    });
    expect(anchoredPlayheadAfterProject(prev, empty, 40)).toBe(0);
  });

  it("keeps repeated-source clips on the matching occurrence instead of jumping to an earlier repeat", () => {
    const prev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 50,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1",
              source_start: 0,
              source_end: 10,
              timeline_start: 0,
              timeline_end: 10,
            }),
            clip({
              id: "mid",
              source_id: "src-mid",
              recording_key: "rk-mid",
              source_start: 0,
              source_end: 30,
              timeline_start: 10,
              timeline_end: 40,
            }),
            clip({
              id: "c2",
              source_start: 0,
              source_end: 10,
              timeline_start: 40,
              timeline_end: 50,
            }),
          ],
        },
        clip_count: 3,
      },
    });
    // Upstream cut [20, 25) shifts c2 from [40, 50) to [35, 45).
    const next = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 45,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1",
              source_start: 0,
              source_end: 10,
              timeline_start: 0,
              timeline_end: 10,
            }),
            clip({
              id: "mid-a",
              source_id: "src-mid",
              recording_key: "rk-mid",
              source_start: 0,
              source_end: 10,
              timeline_start: 10,
              timeline_end: 20,
            }),
            clip({
              id: "mid-b",
              source_id: "src-mid",
              recording_key: "rk-mid",
              source_start: 15,
              source_end: 30,
              timeline_start: 20,
              timeline_end: 35,
            }),
            clip({
              id: "c2",
              source_start: 0,
              source_end: 10,
              timeline_start: 35,
              timeline_end: 45,
            }),
          ],
        },
        clip_count: 4,
      },
    });

    expect(anchoredPlayheadAfterProject(prev, next, 45)).toBe(40);
  });

  it("shifts playhead right when an upstream insertion pushes audio later", () => {
    const prev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: { tracks: { host: [clip()] }, clip_count: 1 },
    });
    const next = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 70,
      clips: {
        tracks: {
          host: [
            clip({
              id: "intro",
              source_id: "src-intro",
              recording_key: "rk-intro",
              source_start: 0,
              source_end: 10,
              timeline_start: 0,
              timeline_end: 10,
            }),
            clip({
              id: "c1",
              source_start: 0,
              source_end: 60,
              timeline_start: 10,
              timeline_end: 70,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    expect(anchoredPlayheadAfterProject(prev, next, 22)).toBe(32);
  });

  it("jumps to the next surviving audio on a lift/gap cut or whole-clip deletion spanning the playhead", () => {
    const prev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: { tracks: { host: [clip()] }, clip_count: 1 },
    });
    // Non-ripple lift cut removes [20, 30), leaving a silent hole before [30, 60).
    const lifted = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1-a",
              source_start: 0,
              source_end: 20,
              timeline_start: 0,
              timeline_end: 20,
            }),
            clip({
              id: "c1-b",
              source_start: 30,
              source_end: 60,
              timeline_start: 30,
              timeline_end: 60,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    expect(anchoredPlayheadAfterProject(prev, lifted, 25)).toBe(30);

    // Whole-clip deletion of clipA + clipB leaves clipC rippled to [0, 10): lands at 0 (clipC start).
    const multiPrev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 30,
      clips: {
        tracks: {
          host: [
            clip({
              id: "a",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 0,
              source_end: 10,
              timeline_start: 0,
              timeline_end: 10,
            }),
            clip({
              id: "b",
              source_id: "src-b",
              recording_key: "rk-b",
              source_start: 0,
              source_end: 10,
              timeline_start: 10,
              timeline_end: 20,
            }),
            clip({
              id: "c",
              source_id: "src-c",
              recording_key: "rk-c",
              source_start: 0,
              source_end: 10,
              timeline_start: 20,
              timeline_end: 30,
            }),
          ],
        },
        clip_count: 3,
      },
    });
    const multiNext = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 10,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c",
              source_id: "src-c",
              recording_key: "rk-c",
              source_start: 0,
              source_end: 10,
              timeline_start: 0,
              timeline_end: 10,
            }),
          ],
        },
        clip_count: 1,
      },
    });
    expect(anchoredPlayheadAfterProject(multiPrev, multiNext, 15)).toBe(0);

    // Duration-only shrink below playhead still clamps cleanly.
    const shrunkDuration = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 18,
      clips: prev.clips,
    });
    expect(anchoredPlayheadAfterProject(prev, shrunkDuration, 40)).toBe(18);
  });

  it("keeps playhead on surviving peer dialogue when a single-track punch delete cuts one speaker", () => {
    const prev = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          alice: [
            clip({
              id: "a1",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
            }),
          ],
          bob: [
            clip({
              id: "b1",
              track_id: "bob",
              source_id: "src-b",
              recording_key: "rk-b",
            }),
          ],
        },
        clip_count: 2,
      },
    });
    const punchAlice = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          alice: [
            clip({
              id: "a1-a",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 0,
              source_end: 20,
              timeline_start: 0,
              timeline_end: 20,
            }),
            clip({
              id: "a1-b",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 30,
              source_end: 60,
              timeline_start: 30,
              timeline_end: 60,
            }),
          ],
          bob: prev.clips.tracks.bob!,
        },
        clip_count: 3,
      },
    });
    const punchBob = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          alice: prev.clips.tracks.alice!,
          bob: [
            clip({
              id: "b1-a",
              track_id: "bob",
              source_id: "src-b",
              recording_key: "rk-b",
              source_start: 0,
              source_end: 20,
              timeline_start: 0,
              timeline_end: 20,
            }),
            clip({
              id: "b1-b",
              track_id: "bob",
              source_id: "src-b",
              recording_key: "rk-b",
              source_start: 30,
              source_end: 60,
              timeline_start: 30,
              timeline_end: 60,
            }),
          ],
        },
        clip_count: 3,
      },
    });

    // Direct survival on the uncut speaker keeps playhead at 25s regardless of track order.
    expect(anchoredPlayheadAfterProject(prev, punchAlice, 25)).toBeNull();
    expect(anchoredPlayheadAfterProject(prev, punchBob, 25)).toBeNull();
  });

  it("jumps forward to the next clip across sources and peer tracks on tail lift cuts and non-ripple deletes", () => {
    // 1. Lift/gap tail cut [20, 30) on c1 [0, 30) followed by different-source c2 [30, 60) -> jumps to 30, not 20.
    const sameTrackPrev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1",
              source_id: "src-1",
              recording_key: "rk-1",
              source_start: 0,
              source_end: 30,
              timeline_start: 0,
              timeline_end: 30,
            }),
            clip({
              id: "c2",
              source_id: "src-2",
              recording_key: "rk-2",
              source_start: 0,
              source_end: 30,
              timeline_start: 30,
              timeline_end: 60,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    const sameTrackNext = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1",
              source_id: "src-1",
              recording_key: "rk-1",
              source_start: 0,
              source_end: 20,
              timeline_start: 0,
              timeline_end: 20,
            }),
            sameTrackPrev.clips.tracks.host![1]!,
          ],
        },
        clip_count: 2,
      },
    });
    expect(anchoredPlayheadAfterProject(sameTrackPrev, sameTrackNext, 25)).toBe(
      30,
    );

    // 2. Lift/gap tail cut [20, 30) on alice [0, 30) followed by peer bob [30, 60) -> jumps to 30, not 20.
    const peerPrev = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          alice: [
            clip({
              id: "a1",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 0,
              source_end: 30,
              timeline_start: 0,
              timeline_end: 30,
            }),
          ],
          bob: [
            clip({
              id: "b1",
              track_id: "bob",
              source_id: "src-b",
              recording_key: "rk-b",
              source_start: 0,
              source_end: 30,
              timeline_start: 30,
              timeline_end: 60,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    const peerNext = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          alice: [
            clip({
              id: "a1",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 0,
              source_end: 20,
              timeline_start: 0,
              timeline_end: 20,
            }),
          ],
          bob: peerPrev.clips.tracks.bob!,
        },
        clip_count: 2,
      },
    });
    expect(anchoredPlayheadAfterProject(peerPrev, peerNext, 25)).toBe(30);

    // 3. Non-ripple delete of alice a1 [10, 30) at 25s with peer bob b0 [15, 23) + b2 [32, 50)
    // skips already-played b0 and jumps forward to b2 at 32s (never rewinding to 15s).
    const deletePrev = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 50,
      clips: {
        tracks: {
          alice: [
            clip({
              id: "a1",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 0,
              source_end: 20,
              timeline_start: 10,
              timeline_end: 30,
            }),
          ],
          bob: [
            clip({
              id: "b0",
              track_id: "bob",
              source_id: "src-b0",
              recording_key: "rk-b0",
              source_start: 0,
              source_end: 8,
              timeline_start: 15,
              timeline_end: 23,
            }),
            clip({
              id: "b2",
              track_id: "bob",
              source_id: "src-b2",
              recording_key: "rk-b2",
              source_start: 0,
              source_end: 18,
              timeline_start: 32,
              timeline_end: 50,
            }),
          ],
        },
        clip_count: 3,
      },
    });
    const deleteNext = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 50,
      clips: {
        tracks: {
          alice: [],
          bob: deletePrev.clips.tracks.bob!,
        },
        clip_count: 2,
      },
    });
    expect(anchoredPlayheadAfterProject(deletePrev, deleteNext, 25)).toBe(32);
  });

  it("does not falsely match adjacent-source clips, honors max surviving preceding end, and resists teaser/recap repeats", () => {
    // 1. Adjacent-source split clips: deleting a0 [0, 10) (source 0..10) + b0 [10, 20) at 15s
    // leaves a1 [0, 20) (source 10..30). Must jump to 0 (start of unheard a1), not EOF 20.
    const adjPrev = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 40,
      clips: {
        tracks: {
          alice: [
            clip({
              id: "a0",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 0,
              source_end: 10,
              timeline_start: 0,
              timeline_end: 10,
            }),
            clip({
              id: "a1",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 10,
              source_end: 30,
              timeline_start: 20,
              timeline_end: 40,
            }),
          ],
          bob: [
            clip({
              id: "b0",
              track_id: "bob",
              source_id: "src-b",
              recording_key: "rk-b",
              source_start: 0,
              source_end: 10,
              timeline_start: 10,
              timeline_end: 20,
            }),
          ],
        },
        clip_count: 3,
      },
    });
    const adjNext = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 20,
      clips: {
        tracks: {
          alice: [
            clip({
              id: "a1",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 10,
              source_end: 30,
              timeline_start: 0,
              timeline_end: 20,
            }),
          ],
          bob: [],
        },
        clip_count: 1,
      },
    });
    expect(anchoredPlayheadAfterProject(adjPrev, adjNext, 15)).toBe(0);

    // 2. Outward right-edge trim of preceding clip must not shift playhead sitting in gap.
    const gapPrev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 30,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1",
              source_start: 0,
              source_end: 10,
              timeline_start: 0,
              timeline_end: 10,
            }),
          ],
        },
        clip_count: 1,
      },
    });
    const gapExtended = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 30,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1",
              source_start: 0,
              source_end: 15,
              timeline_start: 0,
              timeline_end: 15,
            }),
          ],
        },
        clip_count: 1,
      },
    });
    expect(anchoredPlayheadAfterProject(gapPrev, gapExtended, 12)).toBeNull();

    // 3. Multi-track max surviving preceding end: trimming a0 [10, 24)->[10, 18) and deleting
    // a1 [24, 35) while peer bob b0 [19, 23) survives must jump to b2 at 36s, not rewind to 19s.
    const shrinkPrev = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 50,
      clips: {
        tracks: {
          alice: [
            clip({
              id: "a0",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 10,
              source_end: 24,
              timeline_start: 10,
              timeline_end: 24,
            }),
            clip({
              id: "a1",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 24,
              source_end: 35,
              timeline_start: 24,
              timeline_end: 35,
            }),
          ],
          bob: [
            clip({
              id: "b0",
              track_id: "bob",
              source_id: "src-b0",
              recording_key: "rk-b0",
              source_start: 0,
              source_end: 4,
              timeline_start: 19,
              timeline_end: 23,
            }),
            clip({
              id: "b2",
              track_id: "bob",
              source_id: "src-b2",
              recording_key: "rk-b2",
              source_start: 0,
              source_end: 14,
              timeline_start: 36,
              timeline_end: 50,
            }),
          ],
        },
        clip_count: 4,
      },
    });
    const shrinkNext = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 50,
      clips: {
        tracks: {
          alice: [
            clip({
              id: "a0",
              track_id: "alice",
              source_id: "src-a",
              recording_key: "rk-a",
              source_start: 10,
              source_end: 18,
              timeline_start: 10,
              timeline_end: 18,
            }),
          ],
          bob: shrinkPrev.clips.tracks.bob!,
        },
        clip_count: 3,
      },
    });
    expect(anchoredPlayheadAfterProject(shrinkPrev, shrinkNext, 25)).toBe(36);

    // 4a. Cold-open teaser repeat: ripple-cutting [30, 40) inside main [10, 70) at 32s must
    // land at 30s, never teleporting back to teaser [0, 10).
    const teaserPrev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 70,
      clips: {
        tracks: {
          host: [
            clip({
              id: "teaser",
              source_start: 25,
              source_end: 35,
              timeline_start: 0,
              timeline_end: 10,
            }),
            clip({
              id: "main",
              source_start: 0,
              source_end: 60,
              timeline_start: 10,
              timeline_end: 70,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    const teaserNext = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            teaserPrev.clips.tracks.host![0]!,
            clip({
              id: "main-a",
              source_start: 0,
              source_end: 20,
              timeline_start: 10,
              timeline_end: 30,
            }),
            clip({
              id: "main-b",
              source_start: 30,
              source_end: 60,
              timeline_start: 30,
              timeline_end: 60,
            }),
          ],
        },
        clip_count: 3,
      },
    });
    expect(anchoredPlayheadAfterProject(teaserPrev, teaserNext, 32)).toBe(30);
    // Even when playheadSec inside the cut shares sourceSec (27) with teaser [25..35],
    // Pass 1 must exclude the unmerged teaser and jump to 30, never 2s.
    expect(anchoredPlayheadAfterProject(teaserPrev, teaserNext, 37)).toBe(30);

    // 4b. Outro recap repeat: lift-cutting [20, 30) of main [0, 30) at 27s with c2 [30, 50)
    // and recap [50, 60) (source 15..25) must jump to c2 at 30s, never skipping to EOF 60s.
    const recapPrev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            clip({
              id: "main",
              source_start: 0,
              source_end: 30,
              timeline_start: 0,
              timeline_end: 30,
            }),
            clip({
              id: "c2",
              source_id: "src-2",
              recording_key: "rk-2",
              source_start: 0,
              source_end: 20,
              timeline_start: 30,
              timeline_end: 50,
            }),
            clip({
              id: "recap",
              source_start: 15,
              source_end: 25,
              timeline_start: 50,
              timeline_end: 60,
            }),
          ],
        },
        clip_count: 3,
      },
    });
    const recapNext = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            clip({
              id: "main",
              source_start: 0,
              source_end: 20,
              timeline_start: 0,
              timeline_end: 20,
            }),
            recapPrev.clips.tracks.host![1]!,
            recapPrev.clips.tracks.host![2]!,
          ],
        },
        clip_count: 3,
      },
    });
    expect(anchoredPlayheadAfterProject(recapPrev, recapNext, 27)).toBe(30);
    // Even when playheadSec inside the cut shares sourceSec (22) with recap [15..25],
    // Pass 1 must exclude the unmerged recap and jump to c2 at 30, never 57s.
    expect(anchoredPlayheadAfterProject(recapPrev, recapNext, 22)).toBe(30);
  });

  it("preserves Undo/heal-join merges, follows cross-track moves, and handles positive ClipTiming step holes", () => {
    // 1. Undo / heal-join merging split c1a [0, 20) + c1b [20, 60) back into c1a [0, 60):
    // playhead at 35s (in c1b) stays anchored at 35s via healed c1a.
    const splitPrev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1a",
              source_start: 0,
              source_end: 20,
              timeline_start: 0,
              timeline_end: 20,
            }),
            clip({
              id: "c1b",
              source_start: 20,
              source_end: 60,
              timeline_start: 20,
              timeline_end: 60,
            }),
          ],
        },
        clip_count: 2,
      },
    });
    const healedNext = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1a",
              source_start: 0,
              source_end: 60,
              timeline_start: 0,
              timeline_end: 60,
            }),
          ],
        },
        clip_count: 1,
      },
    });
    expect(anchoredPlayheadAfterProject(splitPrev, healedNext, 35)).toBeNull();

    // 2. Cross-track move onto an empty dialogue track (and one with an earlier clip):
    // moving b1 [10, 30) from bob to alice at [12, 32) shifts playhead 15 -> 17.
    const movePrev = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 40,
      clips: {
        tracks: {
          alice: [],
          bob: [
            clip({
              id: "b1",
              track_id: "bob",
              source_id: "src-b",
              recording_key: "rk-b",
              source_start: 0,
              source_end: 20,
              timeline_start: 10,
              timeline_end: 30,
            }),
          ],
        },
        clip_count: 1,
      },
    });
    const moveNext = minimalProject({
      tracks: [sampleTrack({ id: "alice" }), sampleTrack({ id: "bob" })],
      timeline_duration_sec: 40,
      clips: {
        tracks: {
          alice: [
            clip({
              id: "b1",
              track_id: "alice",
              source_id: "src-b",
              recording_key: "rk-b",
              source_start: 0,
              source_end: 20,
              timeline_start: 12,
              timeline_end: 32,
            }),
          ],
          bob: [],
        },
        clip_count: 1,
      },
    });
    expect(anchoredPlayheadAfterProject(movePrev, moveNext, 15)).toBe(17);

    // 3. Positive ClipTiming step hole ({ at: 10, delta_sec: 5 } -> alignment hole [10, 15)):
    // an unrelated tail trim [55, 65) must NOT jump playhead from 12s to 17s.
    const holePrev = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 65,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1",
              source_start: 0,
              source_end: 60,
              timeline_start: 0,
              timeline_end: 65,
              timing: {
                method: "step",
                micro_fade_ms: 5,
                steps: [{ at: 10, delta_sec: 5 }],
              },
            }),
          ],
        },
        clip_count: 1,
      },
    });
    const holeTailTrim = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 55,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1",
              source_start: 0,
              source_end: 50,
              timeline_start: 0,
              timeline_end: 55,
              timing: {
                method: "step",
                micro_fade_ms: 5,
                steps: [{ at: 10, delta_sec: 5 }],
              },
            }),
          ],
        },
        clip_count: 1,
      },
    });
    expect(anchoredPlayheadAfterProject(holePrev, holeTailTrim, 12)).toBeNull();

    // Upstream shift of a clip containing a positive step hole preserves offset within the hole.
    const holeShifted = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 61,
      clips: {
        tracks: {
          host: [
            clip({
              id: "c1",
              source_start: 4,
              source_end: 60,
              timeline_start: 0,
              timeline_end: 61,
              timing: {
                method: "step",
                micro_fade_ms: 5,
                steps: [{ at: 10, delta_sec: 5 }],
              },
            }),
          ],
        },
        clip_count: 1,
      },
    });
    expect(anchoredPlayheadAfterProject(holePrev, holeShifted, 12)).toBe(8);
  });
});

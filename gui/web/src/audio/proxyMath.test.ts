import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { at, first, recordAt } from "../test/at";
import { minimalProject } from "../test/fixtures";
import { SRC_ROOT } from "../test/sourceFiles";
import { TIMED_CASES, timedRow } from "../test/timedCases";
import type { ClipRow } from "../types/project";
import { muteGainAt } from "./gainCurve";
import {
  buildSchedule,
  chunkFileStartSec,
  chunkIndexForSource,
  episodeEndSec,
  LegacyProxyOccurrencesError,
  manifestChunkRefs,
  offsetInChunk,
  type ProxyManifest,
  parseProxyManifest,
  projectProxyBasis,
  proxyArtifactKey,
  proxyBasisKey,
  proxyClipsByTrack,
} from "./proxyMath";

function clip(partial: Partial<ClipRow> & Pick<ClipRow, "id">): ClipRow {
  return {
    track_id: "host",
    source_start: 0,
    source_end: 10,
    timeline_start: 0,
    timeline_end: 10,
    fade_in_ms: 0,
    fade_out_ms: 0,
    join_in_mode: "fade",
    source_id: null,
    source_duration_sec: null,
    recording_key: null,
    ...partial,
  };
}

function manifest(): ProxyManifest {
  return {
    mode: "edited",
    revision: "revision",
    project_basis: { history_head_id: "root", render_hashes: {}, clips: {} },
    tracks: {
      host: {
        hash: "a".repeat(16),
        chunk_sec: 60,
        overlap_ms: 200,
        chunk_count: 2,
        duration_sec: 120,
        urls: ["legacy0", "legacy1"],
      },
    },
    artifacts: {},
    occurrences: {},
  };
}

describe("proxyMath", () => {
  it("drops the fades at a cut join, as render does", () => {
    const slices = buildSchedule(
      [
        clip({
          id: "c1",
          source_start: 0,
          source_end: 2,
          timeline_start: 0,
          timeline_end: 2,
          fade_in_ms: 20,
          fade_out_ms: 30,
        }),
        clip({
          id: "c2",
          source_start: 3,
          source_end: 5,
          timeline_start: 2,
          timeline_end: 4,
          fade_in_ms: 40,
          fade_out_ms: 50,
          join_in_mode: "cut",
          join_left_clip_id: "c1",
        }),
      ],
      0,
      10,
      manifest(),
    );
    const a = at(slices, 0);
    const b = at(slices, 1);
    expect(a.envelope.fadeInSec).toBeCloseTo(0.02);
    expect(a.envelope.fadeOutSec).toBe(0);
    expect(b.envelope.fadeInSec).toBe(0);
    expect(b.envelope.fadeOutSec).toBeCloseTo(0.05);
  });

  it("carries each clip's gain as a linear factor", () => {
    const slices = buildSchedule(
      [
        clip({
          id: "c1",
          source_end: 2,
          timeline_end: 2,
          gain_db: 6,
        }),
        clip({
          id: "c2",
          source_start: 2,
          source_end: 4,
          timeline_start: 2,
          timeline_end: 4,
          gain_db: -12,
        }),
        clip({
          id: "c3",
          source_start: 4,
          source_end: 6,
          timeline_start: 4,
          timeline_end: 6,
        }),
      ],
      0,
      10,
      manifest(),
    );
    const a = at(slices, 0);
    const b = at(slices, 1);
    const c = at(slices, 2);
    expect(a.envelope.gainLinear).toBeCloseTo(10 ** (6 / 20));
    expect(b.envelope.gainLinear).toBeCloseTo(10 ** (-12 / 20));
    expect(c.envelope.gainLinear).toBe(1);
  });

  it("keeps a first clip's fade-in when its leftover mode is cut", () => {
    const c1 = first(
      buildSchedule(
        [
          clip({
            id: "c1",
            source_start: 0,
            source_end: 2,
            timeline_start: 0,
            timeline_end: 2,
            fade_in_ms: 20,
            join_in_mode: "cut",
            join_left_clip_id: null,
          }),
        ],
        0,
        10,
        manifest(),
      ),
    );
    expect(c1.envelope.fadeInSec).toBeCloseTo(0.02);
  });

  it("maps source seconds to chunk indices", () => {
    expect(chunkIndexForSource(0, 60)).toBe(0);
    expect(chunkIndexForSource(59.9, 60)).toBe(0);
    expect(chunkIndexForSource(60, 60)).toBe(1);
  });

  it("computes chunk file starts with overlap", () => {
    expect(chunkFileStartSec(0, 60, 200)).toBe(0);
    expect(chunkFileStartSec(1, 60, 200)).toBeCloseTo(59.8);
  });

  it("offsets within a chunk including overlap trim", () => {
    expect(offsetInChunk(60, 1, 60, 200)).toBeCloseTo(0.2);
  });

  it("splits a clip across chunk boundaries", () => {
    const slices = buildSchedule(
      [
        clip({
          id: "c1",
          source_start: 50,
          source_end: 70,
          timeline_start: 0,
          timeline_end: 20,
        }),
      ],
      0,
      30,
      manifest(),
    );
    expect(slices.length).toBe(2);
    expect(at(slices, 0).chunk.index).toBe(0);
    expect(at(slices, 1).chunk.index).toBe(1);
    expect(at(slices, 0).durationSec + at(slices, 1).durationSec).toBeCloseTo(
      20,
    );
  });

  it("retains the full clip envelope across chunk slices", () => {
    const slices = buildSchedule(
      [
        clip({
          id: "c1",
          source_start: 50,
          source_end: 70,
          timeline_start: 0,
          timeline_end: 20,
          fade_in_ms: 40,
          fade_out_ms: 50,
        }),
      ],
      0,
      30,
      manifest(),
    );
    expect(at(slices, 0).envelope.fadeInSec).toBeCloseTo(0.04);
    expect(at(slices, 0).envelope.fadeOutSec).toBeCloseTo(0.05);
    expect(at(slices, 1).envelope.fadeInSec).toBeCloseTo(0.04);
    expect(at(slices, 1).envelope.fadeOutSec).toBeCloseTo(0.05);
  });

  it("takes the volume envelope of the lane the clip sits on, as render does", () => {
    const hostLine = [{ time: 0, value: 0.5 }];
    const guestLine = [{ time: 0, value: 2 }];
    const onGuestLane = first(
      buildSchedule(
        [clip({ id: "c1", track_id: "guest", origin_track_id: "host" })],
        0,
        30,
        manifest(),
        { host: hostLine, guest: guestLine },
      ),
    );
    expect(onGuestLane.envelope.volume).toEqual(guestLine);
  });

  it("carries the clip's mute regions with where its source starts", () => {
    const slice = first(
      buildSchedule(
        [
          clip({
            id: "c1",
            source_start: 4,
            source_end: 8,
            timeline_start: 10,
            timeline_end: 14,
            mute_regions: [{ start_s: 5, end_s: 6, gain_db: -12 }],
          }),
        ],
        0,
        30,
        manifest(),
      ),
    );
    expect(slice.envelope.sourceStartSec).toBe(4);
    expect(slice.envelope.mute).toEqual([
      {
        start: 5,
        end: 6,
        fadeOutSec: 0.005,
        fadeInSec: 0.005,
        gain: expect.closeTo(0.2512, 3),
        before: 1,
        after: 1,
      },
    ]);
  });

  it("mutes transcript-ignored words with the clip's own regions", () => {
    const slice = first(
      buildSchedule(
        [
          clip({
            id: "c1",
            mute_regions: [{ start_s: 1, end_s: 2 }],
            ignored_word_regions: [{ start_s: 5, end_s: 6 }],
          }),
        ],
        0,
        30,
        manifest(),
      ),
    );
    expect(slice.envelope.mute.map((span) => [span.start, span.end])).toEqual([
      [1, 2],
      [5, 6],
    ]);
  });

  it("leaves the mutes to an occurrence proxy that already has them baked in", () => {
    const artifactId = "b".repeat(64);
    const m: ProxyManifest = {
      ...manifest(),
      artifacts: {
        [artifactId]: {
          hash: artifactId,
          chunk_sec: 60,
          overlap_ms: 0,
          chunk_count: 1,
          duration_sec: 60,
          urls: ["variant0"],
        },
      },
      occurrences: {
        c1: { artifactId, outputTrackId: "host", bakesMutes: true },
      },
    };
    const slice = first(
      buildSchedule(
        [
          clip({
            id: "c1",
            mute_regions: [{ start_s: 1, end_s: 2, gain_db: -6 }],
          }),
        ],
        0,
        30,
        m,
      ),
    );
    expect(slice.envelope.mute).toEqual([]);
  });

  it("keeps the clip's mutes on a recording proxy that does not bake them", () => {
    const artifactId = "c".repeat(64);
    const base = manifest();
    const m: ProxyManifest = {
      ...base,
      artifacts: {
        [artifactId]: {
          hash: artifactId,
          chunk_sec: 60,
          overlap_ms: 0,
          chunk_count: 1,
          duration_sec: 60,
          urls: ["recording0"],
        },
      },
      occurrences: {
        c1: { artifactId, outputTrackId: "host", bakesMutes: false },
      },
    };
    const slice = first(
      buildSchedule(
        [
          clip({
            id: "c1",
            mute_regions: [{ start_s: 1, end_s: 2 }],
            off_speaker_mute_regions: [
              { start_s: 3, end_s: 4, fade_out_ms: 20, fade_in_ms: 30 },
            ],
          }),
        ],
        0,
        30,
        m,
      ),
    );
    expect(slice.chunk.kind).toBe("artifact");
    expect(slice.chunk.artifactId).toBe(artifactId);
    expect(slice.envelope.mute.map((span) => [span.start, span.end])).toEqual([
      [1, 2],
    ]);
    expect(slice.envelope.automaticMute).toEqual([
      { start: 3, end: 4, fadeOutSec: 0.02, fadeInSec: 0.03 },
    ]);
  });

  it("plays each edge's own curve, and forces linear where a cut or a blended join sets the edge", () => {
    const curved = {
      source_duration_sec: 10,
      fade_in_ms: 400,
      fade_out_ms: 400,
      fade_in_curve: "s" as const,
      fade_out_curve: "equal_power" as const,
    };
    const plain = buildSchedule(
      [clip({ id: "c1", ...curved })],
      0,
      20,
      manifest(),
    );
    expect(at(plain, 0).envelope).toMatchObject({
      fadeInCurve: "s",
      fadeOutCurve: "equal_power",
    });
    const cut = buildSchedule(
      [
        clip({ id: "a", source_end: 2, timeline_end: 2, ...curved }),
        clip({
          id: "b",
          source_start: 2,
          source_end: 4,
          timeline_start: 2,
          timeline_end: 4,
          join_left_clip_id: "a",
          join_in_mode: "cut",
          ...curved,
        }),
      ],
      0,
      20,
      manifest(),
    );
    expect(at(cut, 0).envelope).toMatchObject({
      fadeOutSec: 0,
      fadeOutCurve: "linear",
      fadeInCurve: "s",
    });
    expect(at(cut, 1).envelope).toMatchObject({
      fadeInSec: 0,
      fadeInCurve: "linear",
      fadeOutCurve: "equal_power",
    });
    const blended = buildSchedule(
      [
        clip({ id: "a", source_end: 2, timeline_end: 2, ...curved }),
        clip({
          id: "b",
          source_start: 2,
          source_end: 4,
          timeline_start: 2,
          timeline_end: 4,
          join_left_clip_id: "a",
          join_in_mode: "crossfade",
          join_crossfade_ms: 200,
          join_borrow_sec: 0.1,
          ...curved,
        }),
      ],
      0,
      20,
      manifest(),
    );
    expect(at(blended, 0).envelope).toMatchObject({
      fadeOutSec: expect.closeTo(0.2, 9),
      fadeOutCurve: "linear",
    });
    expect(at(blended, 1).envelope).toMatchObject({
      fadeInSec: expect.closeTo(0.2, 9),
      fadeInCurve: "linear",
    });
  });

  it("blends a crossfade join around the seam and leaves later clips where they are, as render does", () => {
    const join = {
      source_duration_sec: 10,
      join_in_mode: "crossfade" as const,
      join_crossfade_ms: 200,
      join_borrow_sec: 0.1,
      fade_in_ms: 400,
      fade_out_ms: 400,
    };
    const slices = buildSchedule(
      [
        clip({
          id: "a",
          source_start: 0,
          source_end: 2,
          timeline_start: 0,
          timeline_end: 2,
          source_duration_sec: 10,
          fade_out_ms: 400,
        }),
        clip({
          id: "b",
          source_start: 2,
          source_end: 4,
          timeline_start: 2,
          timeline_end: 4,
          join_left_clip_id: "a",
          ...join,
        }),
        clip({
          id: "c",
          source_start: 4,
          source_end: 6,
          timeline_start: 4.5,
          timeline_end: 6.5,
        }),
      ],
      0,
      20,
      manifest(),
    );
    const a = at(slices, 0);
    const b = at(slices, 1);
    const c = at(slices, 2);
    expect(a.whenTimelineSec).toBe(0);
    expect(a.envelope.fadeOutSec).toBeCloseTo(0.2, 9);
    expect(a.envelope.timelineEndSec).toBeCloseTo(2.1, 9);
    expect(b.whenTimelineSec).toBeCloseTo(1.9, 9);
    expect(b.envelope.timelineStartSec).toBeCloseTo(1.9, 9);
    expect(b.envelope.sourceStartSec).toBeCloseTo(1.9, 9);
    expect(b.envelope.fadeInSec).toBeCloseTo(0.2, 9);
    expect(c.whenTimelineSec).toBeCloseTo(4.5, 9);
  });

  it("places a crossfaded clip from its borrowed head and moves no later clip (#2496, #4885)", () => {
    const join = {
      source_duration_sec: 10,
      join_in_mode: "crossfade" as const,
      join_crossfade_ms: 200,
      join_borrow_sec: 0.1,
      fade_in_ms: 400,
      fade_out_ms: 400,
    };
    const rows = (bStart: number) => [
      clip({
        id: "a",
        timeline_start: 0,
        timeline_end: 2,
        source_end: 2,
        source_duration_sec: 10,
        fade_out_ms: 400,
      }),
      clip({
        id: "b",
        source_start: 2,
        source_end: 4,
        timeline_start: bStart,
        timeline_end: bStart + 2,
        join_left_clip_id: "a",
        ...join,
      }),
      clip({
        id: "c",
        source_start: 4,
        source_end: 6,
        timeline_start: 4.5,
        timeline_end: 6.5,
      }),
    ];
    const early = buildSchedule(rows(1.9), 0, 20, manifest());
    expect(early.map((s) => s.whenTimelineSec)).toEqual([
      0,
      expect.closeTo(1.8, 9),
      expect.closeTo(4.5, 9),
    ]);
    const late = buildSchedule(rows(2.04), 0, 20, manifest());
    expect(at(late, 1).whenTimelineSec).toBeCloseTo(1.9, 9);
  });

  it("keeps a plain join gap inside the tolerance as silence (#2496)", () => {
    const slices = buildSchedule(
      [
        clip({ id: "a", timeline_start: 0, timeline_end: 2 }),
        clip({
          id: "b",
          timeline_start: 2.04,
          timeline_end: 4.04,
          join_left_clip_id: "a",
          join_in_mode: "cut",
        }),
        clip({ id: "c", timeline_start: 5, timeline_end: 6 }),
      ],
      0,
      20,
      manifest(),
    );
    expect(slices.map((s) => s.whenTimelineSec)).toEqual([0, 2.04, 5]);
    // Each edge facing the short gap gets the declick fade, a cut join
    // included. The longer gap before c keeps each edge's own fade.
    const a = at(slices, 0);
    const b = at(slices, 1);
    const c = at(slices, 2);
    expect(a.envelope.fadeInSec).toBe(0);
    expect(a.envelope.fadeOutSec).toBeCloseTo(0.01, 9);
    expect(b.envelope.fadeInSec).toBeCloseTo(0.01, 9);
    expect(b.envelope.fadeOutSec).toBe(0);
    expect(c.envelope.fadeInSec).toBe(0);
    expect(c.envelope.fadeOutSec).toBe(0);
  });

  it("keeps a longer stored fade on an edge facing a short gap", () => {
    const slices = buildSchedule(
      [
        clip({ id: "a", timeline_start: 0, timeline_end: 2, fade_out_ms: 80 }),
        clip({ id: "b", timeline_start: 2.02, timeline_end: 2.024 }),
      ],
      0,
      20,
      manifest(),
    );
    const a = at(slices, 0);
    const b = at(slices, 1);
    expect(a.envelope.fadeOutSec).toBeCloseTo(0.08, 9);
    // A clip shorter than two declicks fades over half its length.
    expect(b.envelope.fadeInSec).toBeCloseTo(0.002, 9);
  });

  it("leaves a blocked or other-lane crossfade join where it was authored", () => {
    const rows = [
      clip({ id: "a", timeline_start: 0, timeline_end: 2, fade_out_ms: 100 }),
      clip({
        id: "b",
        timeline_start: 2,
        timeline_end: 4,
        join_left_clip_id: "a",
        join_in_mode: "crossfade",
        join_crossfade_ms: 0,
        join_crossfade_blocked: "no_fade_in",
        fade_in_ms: 0,
      }),
      clip({
        id: "other",
        track_id: "guest",
        timeline_start: 5,
        timeline_end: 6,
        join_left_clip_id: "x",
        join_in_mode: "crossfade",
        join_crossfade_ms: 100,
      }),
    ];
    const base = manifest();
    const m: ProxyManifest = {
      ...base,
      tracks: { ...base.tracks, guest: recordAt(base.tracks, "host") },
    };
    const slices = buildSchedule(rows, 0, 20, m);
    expect(slices.map((s) => s.whenTimelineSec)).toEqual([0, 2, 5]);
    expect(at(slices, 1).envelope.fadeInSec).toBe(0);
  });

  it("carries off-speaker mutes, except on a clip whose occurrence proxy bakes them in", () => {
    const regions = [{ start_s: 1, end_s: 2, fade_out_ms: 20, fade_in_ms: 30 }];
    const plain = first(
      buildSchedule(
        [clip({ id: "c1", off_speaker_mute_regions: regions })],
        0,
        30,
        manifest(),
      ),
    );
    expect(plain.envelope.automaticMute).toEqual([
      { start: 1, end: 2, fadeOutSec: 0.02, fadeInSec: 0.03 },
    ]);
    const artifactId = "b".repeat(16);
    const m = manifest();
    const baked: ProxyManifest = {
      ...m,
      artifacts: { [artifactId]: recordAt(m.tracks, "host") },
      occurrences: {
        c1: { artifactId, outputTrackId: "host", bakesMutes: true },
      },
    };
    const slice = first(
      buildSchedule(
        [clip({ id: "c1", off_speaker_mute_regions: regions })],
        0,
        30,
        baked,
      ),
    );
    expect(slice.envelope.automaticMute).toEqual([]);
  });

  it("reads origin media but plays it through the lane the clip sits on, as render does", () => {
    const slices = buildSchedule(
      [
        clip({
          id: "c1",
          track_id: "guest",
          origin_track_id: "host",
          source_start: 0,
          source_end: 2,
          timeline_start: 0,
          timeline_end: 2,
        }),
      ],
      0,
      10,
      manifest(),
    );
    expect(slices[0]?.outputTrackId).toBe("guest");
    expect(slices[0]?.chunk.artifactId).toBe("host");
  });
});

describe("manifest boundary and occurrence scheduling", () => {
  it("requires the complete wire shape and a nonnullable history head", () => {
    const valid = manifest();
    expect(parseProxyManifest(valid)).toEqual(valid);
    for (const key of [
      "revision",
      "project_basis",
      "tracks",
      "artifacts",
      "occurrences",
    ]) {
      const raw: Record<string, unknown> = { ...valid };
      delete raw[key];
      expect(() => parseProxyManifest(raw)).toThrow();
    }
    expect(() =>
      parseProxyManifest({
        ...valid,
        project_basis: { ...valid.project_basis, history_head_id: null },
      }),
    ).toThrow();
    expect(() =>
      parseProxyManifest({
        ...valid,
        tracks: { host: { ...valid.tracks.host, urls: ["one"] } },
      }),
    ).toThrow();
    expect(() =>
      parseProxyManifest({
        ...valid,
        tracks: { host: { ...valid.tracks.host, chunk_sec: 0 } },
      }),
    ).toThrow();
    expect(() =>
      parseProxyManifest({
        ...valid,
        tracks: { host: { ...valid.tracks.host, hash: "bad" } },
      }),
    ).toThrow();
    expect(
      recordAt(
        parseProxyManifest({
          ...valid,
          tracks: { host: { ...valid.tracks.host, hash: "b".repeat(64) } },
        }).tracks,
        "host",
      ).hash,
    ).toHaveLength(64);
  });

  it("reads the manifest mode, Edited when absent", () => {
    const { mode: _mode, ...guest } = manifest();
    expect(parseProxyManifest(guest).mode).toBe("edited");
    const original = { ...manifest(), mode: "original" };
    expect(parseProxyManifest(original)).toEqual(original);
    for (const mode of ["raw", "", null, 1, "Original"])
      expect(() => parseProxyManifest({ ...manifest(), mode })).toThrow(
        "Invalid proxy manifest mode",
      );
  });

  it("rejects an occurrence binding that does not say whether it bakes mutes", () => {
    const artifactId = "b".repeat(64);
    const base = manifest();
    const valid: ProxyManifest = {
      ...base,
      project_basis: {
        ...base.project_basis,
        clips: {
          c1: {
            track_id: "host",
            origin_track_id: "host",
            source_id: null,
            source_start: 0,
            source_end: 1,
            timeline_start: 0,
            timeline_end: 1,
          },
        },
      },
      artifacts: {
        [artifactId]: { ...recordAt(base.tracks, "host"), hash: artifactId },
      },
      occurrences: {
        c1: { artifactId, outputTrackId: "host", bakesMutes: false },
      },
    };
    expect(parseProxyManifest(valid)).toEqual(valid);
    const legacyBinding = { artifactId, outputTrackId: "host" };
    const legacy = { ...valid, occurrences: { c1: legacyBinding } };
    expect(() => parseProxyManifest(legacy)).toThrow(
      LegacyProxyOccurrencesError,
    );

    for (const malformed of [
      { ...legacy, revision: null },
      {
        ...legacy,
        occurrences: { c1: { ...legacyBinding, artifactId: "unknown" } },
      },
      {
        ...legacy,
        occurrences: { c1: { ...legacyBinding, bakesMutes: null } },
      },
      {
        ...legacy,
        project_basis: {
          ...legacy.project_basis,
          clips: {
            ...legacy.project_basis.clips,
            c2: legacy.project_basis.clips.c1,
          },
        },
        occurrences: { ...legacy.occurrences, c2: valid.occurrences.c1 },
      },
    ]) {
      expect(() => parseProxyManifest(malformed)).toThrow();
      expect(() => parseProxyManifest(malformed)).not.toThrow(
        LegacyProxyOccurrencesError,
      );
    }
  });

  it("resolves only the bound occurrence before geometry and routes to the clip's lane", () => {
    const selected = clip({
      id: "selected",
      track_id: "destination",
      origin_track_id: "host",
      source_start: 3,
      source_end: 9,
      timeline_start: 10,
      timeline_end: 16,
      fade_in_ms: 5000,
    });
    const unselected = clip({
      ...selected,
      id: "unselected",
      timeline_start: 20,
      timeline_end: 26,
    });
    const artifactId = "b".repeat(64);
    const m: ProxyManifest = {
      ...manifest(),
      artifacts: {
        [artifactId]: {
          hash: artifactId,
          chunk_sec: 4,
          overlap_ms: 500,
          chunk_count: 3,
          duration_sec: 12,
          urls: ["variant0", "variant1", "variant2"],
        },
      },
      occurrences: {
        selected: {
          artifactId,
          outputTrackId: "secondary-output",
          bakesMutes: true,
        },
      },
    };
    const slices = buildSchedule([selected, unselected], 0, 30, m);
    expect(slices.map((s) => s.chunk.url)).toEqual([
      "variant0",
      "variant1",
      "variant2",
      "legacy0",
    ]);
    expect(slices.map((s) => s.bufferOffsetSec)).toEqual([3, 0.5, 0.5, 3]);
    expect(slices.map((s) => s.outputTrackId)).toEqual([
      "destination",
      "destination",
      "destination",
      "destination",
    ]);
    expect(at(slices, 1).envelope).toEqual(at(slices, 0).envelope);
    expect(at(slices, 3).chunk).toMatchObject({
      kind: "track",
      artifactId: "host",
      hash: "a".repeat(16),
    });
    expect(() =>
      buildSchedule([selected], 0, 30, { ...m, artifacts: {} }),
    ).toThrow();
  });

  it("builds a public basis without recording identity or private choice state", () => {
    const c = clip({
      id: "a",
      track_id: "guest",
      origin_track_id: "host",
      recording_key: "private",
    });
    const project = minimalProject({
      clips: { tracks: { guest: [c] }, clip_count: 1 },
    });
    const basis = projectProxyBasis(project);
    const clipA = recordAt(basis.clips, "a");
    expect(basis.history_head_id).toBe("root");
    expect(clipA.origin_track_id).toBe("host");
    expect(JSON.stringify(basis)).not.toContain("private");
    expect(proxyBasisKey(basis)).toBe(
      proxyBasisKey({ ...basis, clips: { a: { ...clipA } } }),
    );
  });
});

describe("proxy audio identity", () => {
  function audible() {
    return projectProxyBasis(
      minimalProject({
        clips: {
          tracks: {
            host: [clip({ id: "a", source_id: "src" }), clip({ id: "b" })],
          },
          clip_count: 2,
        },
        render_status: {
          needs_rerender: false,
          reconciliation: { stale: false },
          premix: { exists: false },
          proxy_hashes: { host: "h1", guest: "g1" },
        },
      }),
    );
  }

  it("proxyBasisKey ignores history_head_id", () => {
    const basis = audible();
    expect(proxyBasisKey({ ...basis, history_head_id: "after-comment" })).toBe(
      proxyBasisKey(basis),
    );
  });

  it("proxyBasisKey changes for each audible input", () => {
    const basis = audible();
    const clipA = recordAt(basis.clips, "a");
    const key = proxyBasisKey(basis);
    const changed = [
      { ...basis, render_hashes: { ...basis.render_hashes, host: "h2" } },
      {
        ...basis,
        clips: {
          ...basis.clips,
          a: { ...clipA, timeline_start: 1 },
        },
      },
      {
        ...basis,
        clips: { ...basis.clips, a: { ...clipA, track_id: "guest" } },
      },
    ];
    for (const next of changed) expect(proxyBasisKey(next)).not.toBe(key);
  });

  it("proxyArtifactKey follows the render hashes alone", () => {
    const basis = audible();
    const clipA = recordAt(basis.clips, "a");
    const key = proxyArtifactKey(basis);
    expect(
      proxyArtifactKey({
        ...basis,
        history_head_id: "after-cut",
        clips: {
          ...basis.clips,
          a: { ...clipA, track_id: "guest", timeline_start: 12 },
        },
      }),
    ).toBe(key);
    expect(
      proxyArtifactKey({
        ...basis,
        render_hashes: { ...basis.render_hashes, host: "h2" },
      }),
    ).not.toBe(key);
  });
});

describe("manifestChunkRefs", () => {
  it("names every chunk of every track and occurrence artifact, with the URL the manifest gave", () => {
    const art = "b".repeat(64);
    const descriptor = (hash: string, urls: string[]) => ({
      hash,
      chunk_sec: 60,
      overlap_ms: 200,
      chunk_count: urls.length,
      duration_sec: 60 * urls.length,
      urls,
    });
    const refs = manifestChunkRefs({
      ...manifest(),
      tracks: { host: descriptor("a".repeat(64), ["h0", "h1"]) },
      artifacts: { [art]: descriptor(art, ["x0"]) },
    });
    expect(refs).toEqual([
      {
        kind: "track",
        artifactId: "host",
        hash: "a".repeat(64),
        index: 0,
        url: "h0",
      },
      {
        kind: "track",
        artifactId: "host",
        hash: "a".repeat(64),
        index: 1,
        url: "h1",
      },
      { kind: "artifact", artifactId: art, hash: art, index: 0, url: "x0" },
    ]);
  });
});

describe("episodeEndSec", () => {
  const lanes = (...ends: number[]) => ({
    host: ends.map((end, i) => clip({ id: `c${i}`, timeline_end: end })),
  });

  it("keeps a stored duration that is later than every clip", () => {
    expect(episodeEndSec(60, lanes(10, 30))).toBe(60);
  });

  it("uses the last clip end when the stored duration is shorter", () => {
    expect(episodeEndSec(20, lanes(10, 30))).toBe(30);
  });

  it("uses the stored duration when there are no clips", () => {
    expect(episodeEndSec(45, {})).toBe(45);
    expect(episodeEndSec(45, { host: [] })).toBe(45);
  });

  it("uses the last clip end when the stored duration is 0", () => {
    expect(episodeEndSec(0, lanes(12))).toBe(12);
  });

  it("keeps an unknown duration unknown and ignores a non-finite value", () => {
    expect(episodeEndSec(Number.POSITIVE_INFINITY, lanes(30))).toBe(
      Number.POSITIVE_INFINITY,
    );
    expect(episodeEndSec(Number.NaN, lanes(30))).toBe(30);
    expect(episodeEndSec(20, lanes(Number.NaN, 25))).toBe(25);
  });
});

const KEY = JSON.parse(
  readFileSync(
    join(SRC_ROOT, "../../../tests/fixtures/proxy_basis/key.json"),
    "utf8",
  ),
) as {
  view_hashes: string[];
  manifest_hashes: string[];
  clip_fields: string[];
};

function walk(value: unknown, path: readonly string[]): unknown {
  const [head, ...rest] = path;
  if (head === undefined) return value;
  if (!value || typeof value !== "object") return undefined;
  const record = value as Record<string, unknown>;
  if (head !== "*") return walk(record[head], rest);
  return Object.fromEntries(
    Object.entries(record).flatMap(([key, item]) => {
      const found = walk(item, rest);
      return found ? [[key, found]] : [];
    }),
  );
}

describe("the proxy key reads what tests/fixtures/proxy_basis/key.json names", () => {
  const row = clip({
    id: "a",
    track_id: "guest",
    origin_track_id: "host",
    source_id: "src",
    source_start: 1,
    source_end: 4,
    timeline_start: 2,
    timeline_end: 5,
  });
  const project = minimalProject({
    clips: { tracks: { guest: [row] }, clip_count: 1 },
    render_status: {
      needs_rerender: false,
      reconciliation: { stale: false },
      premix: { exists: false },
      tracks: {
        host: { render_hash: "stem-host" },
        guest: { render_hash: "" },
      },
      proxy_hashes: { host: "proxy-host", music: "proxy-music" },
    },
  });

  it("takes the per-track hashes from the view path the contract names", () => {
    expect(projectProxyBasis(project).render_hashes).toEqual(
      walk(project, KEY.view_hashes) ?? {},
    );
  });

  it("matches the manifest's hashes at the path the contract names", () => {
    const wire = {
      revision: "r",
      project_basis: {
        history_head_id: "root",
        render_hashes: { host: "proxy-host" },
        clips: {},
      },
      tracks: {},
      artifacts: {},
      occurrences: {},
    };
    expect(parseProxyManifest(wire).project_basis.render_hashes).toEqual(
      walk(wire.project_basis, KEY.manifest_hashes),
    );
  });

  it("keys each clip on exactly the contract's fields", () => {
    const basis = projectProxyBasis(project);
    const clipA = recordAt(basis.clips, "a");
    expect(Object.keys(clipA).sort()).toEqual([...KEY.clip_fields].sort());
    const key = proxyBasisKey(basis);
    for (const field of KEY.clip_fields) {
      const changed = {
        ...basis,
        clips: { a: { ...clipA, [field]: 99 } },
      };
      expect(proxyBasisKey(changed), field).not.toBe(key);
    }
    const unread = Object.keys(row).filter(
      (field) => field !== "id" && !KEY.clip_fields.includes(field),
    );
    expect(unread.length).toBeGreaterThan(0);
    for (const field of unread) {
      const other = minimalProject({
        ...project,
        clips: {
          tracks: { guest: [{ ...row, [field]: "changed" }] },
          clip_count: 1,
        },
      });
      expect(proxyBasisKey(projectProxyBasis(other)), field).toBe(key);
    }
  });
});

describe("a timed clip plays as the render's shells (#3062)", () => {
  function chunked(chunkSec: number): ProxyManifest {
    const base = manifest();
    const count = Math.ceil(60 / chunkSec);
    return {
      ...base,
      tracks: {
        host: {
          hash: "a".repeat(16),
          chunk_sec: chunkSec,
          overlap_ms: 50,
          chunk_count: count,
          duration_sec: 60,
          urls: Array.from({ length: count }, (_, i) => `chunk${i}`),
        },
      },
    };
  }

  function sourceOf(
    slice: ReturnType<typeof buildSchedule>[number],
    chunkSec: number,
  ) {
    return (
      chunkFileStartSec(slice.chunk.index, chunkSec, 50) + slice.bufferOffsetSec
    );
  }

  const hole = TIMED_CASES.find((c) => c.name === "hole")!;
  const SCENARIOS = TIMED_CASES.flatMap((c) =>
    [8, 3].map((chunkSec) => ({
      c,
      chunkSec,
      name: `${c.name} @${chunkSec}s`,
    })),
  );

  const scaleOf = (c: (typeof TIMED_CASES)[number]) =>
    1 + (c.clip.timing?.drift_ppm ?? 0) * 1e-6;

  it.each(SCENARIOS)("tiles the pieces: $name", ({ c, chunkSec }) => {
    const slices = buildSchedule([timedRow(c)], 0, 200, chunked(chunkSec));
    const scale = scaleOf(c);
    const merged: [number, number, number][] = [];
    for (const s of slices) {
      const last = merged[merged.length - 1];
      const src = sourceOf(s, chunkSec);
      if (
        last &&
        Math.abs(last[1] - s.whenTimelineSec) < 1e-9 &&
        Math.abs(last[2] + (last[1] - last[0]) / scale - src) < 1e-9
      )
        last[1] = s.whenTimelineSec + s.durationSec;
      else
        merged.push([
          s.whenTimelineSec,
          s.whenTimelineSec + s.durationSec,
          src,
        ]);
    }
    const expected = (c.shells?.expect ?? []).map(([srcA, srcB, tlA]) => [
      tlA,
      tlA + (srcB - srcA) * scale,
      srcA,
    ]);
    expect(merged).toHaveLength(expected.length);
    merged.forEach((m, i) => {
      for (let k = 0; k < 3; k++)
        expect(m[k]).toBeCloseTo((expected[i] as number[])[k] as number, 9);
    });
  });

  it.each(SCENARIOS)(
    "plays no hole and no skipped source",
    ({ c, chunkSec, name }) => {
      const slices = buildSchedule([timedRow(c)], 0, 200, chunked(chunkSec));
      for (const [from, to] of c.holes ?? [])
        for (const s of slices)
          expect(
            s.whenTimelineSec < to - 1e-9 &&
              s.whenTimelineSec + s.durationSec > from + 1e-9,
            `${name}: a slice plays inside the hole`,
          ).toBe(false);
      const sources = c.shells?.expect ?? [];
      for (let i = 1; i < sources.length; i++) {
        const skipFrom = (sources[i - 1] as number[])[1] as number;
        const skipTo = (sources[i] as number[])[0] as number;
        for (const s of slices) {
          const src = sourceOf(s, chunkSec);
          expect(
            src < skipTo - 1e-9 &&
              src + s.durationSec / scaleOf(c) > skipFrom + 1e-9,
            `${name}: a slice plays inside the skip`,
          ).toBe(false);
        }
      }
    },
  );

  it("keeps a mute at a source point after the step silent at its mapped timeline point", () => {
    const slices = buildSchedule(
      [timedRow(hole, { mute_regions: [{ start_s: 25, end_s: 26 }] })],
      0,
      200,
      chunked(8),
    );
    const at = (tl: number) =>
      slices.find(
        (s) =>
          s.whenTimelineSec <= tl && tl < s.whenTimelineSec + s.durationSec,
      )!.envelope;
    const sourceAt = (tl: number) => {
      const e = at(tl);
      return e.sourceStartSec + tl - e.timelineStartSec;
    };
    expect(sourceAt(117.5)).toBeCloseTo(25.5, 9);
    expect(muteGainAt(at(117.5).mute, sourceAt(117.5))).toBe(0);
    expect(muteGainAt(at(115.5).mute, sourceAt(115.5))).toBe(1);
  });

  it("borrows into a crossfaded timed clip on its first shell only", () => {
    const left = clip({
      id: "left",
      source_start: 0,
      source_end: 10,
      timeline_start: 90,
      timeline_end: 100,
      source_duration_sec: 60,
    });
    const timed = timedRow(hole, {
      source_duration_sec: 60,
      join_in_mode: "crossfade",
      join_left_clip_id: "left",
      join_crossfade_ms: 200,
      join_borrow_sec: 0.1,
    });
    const slices = buildSchedule([left, timed], 0, 200, chunked(60));
    const envs = new Map(
      slices.map((s) => [s.envelope.sourceStartSec, s.envelope]),
    );
    const first = [...envs.values()].find(
      (e) => Math.abs(e.sourceStartSec - 9.9) < 1e-9,
    );
    expect(first?.fadeInSec).toBeCloseTo(0.2, 9);
    const second = envs.get(20);
    expect(second?.fadeInSec).toBeCloseTo(0.01, 9);
    expect(second?.timelineStartSec).toBe(112);
  });

  it("declicks an edge facing a gap with the lane's micro fade", () => {
    const hole = TIMED_CASES.find((c) => c.name === "hole_micro_fade_25")!;
    const timed = timedRow(hole, { fade_in_ms: 0, fade_out_ms: 0 });
    const after = clip({
      id: "after",
      source_start: 0,
      source_end: 3,
      timeline_start: 132.02,
      timeline_end: 135.02,
    });
    const slices = buildSchedule([timed, after], 0, 200, chunked(60));
    const env = (start: number) =>
      slices.find((s) => s.envelope.timelineStartSec === start)!.envelope;
    expect(env(112).fadeOutSec).toBeCloseTo(0.025, 9);
    expect(env(100).fadeOutSec).toBeCloseTo(0.025, 9);
    expect(env(132.02).fadeInSec).toBeCloseTo(0.025, 9);
  });

  it("cuts after the last shell of a timed parent, not its first", () => {
    const next = clip({
      id: "next",
      source_start: 50,
      source_end: 55,
      timeline_start: 132,
      timeline_end: 137,
      join_in_mode: "cut",
      join_left_clip_id: "a",
    });
    const slices = buildSchedule([timedRow(hole), next], 0, 200, chunked(60));
    const env = (start: number) =>
      slices.find((s) => s.envelope.timelineStartSec === start)!.envelope;
    expect(env(112).fadeOutSec).toBe(0);
    expect(env(100).fadeOutSec).toBeCloseTo(0.01, 9);
    expect(env(132).fadeInSec).toBe(0);
  });

  it("declicks a gap before the first shell only", () => {
    const before = clip({
      id: "before",
      source_start: 0,
      source_end: 3,
      timeline_start: 96.98,
      timeline_end: 99.98,
    });
    const timed = timedRow(hole, { fade_in_ms: 0, fade_out_ms: 0 });
    const slices = buildSchedule([before, timed], 0, 200, chunked(60));
    const env = (start: number) =>
      slices.find((s) => s.envelope.timelineStartSec === start)!.envelope;
    expect(env(100).fadeInSec).toBeCloseTo(0.01, 9);
    expect(env(100).fadeOutSec).toBeCloseTo(0.01, 9);
    expect(env(112).fadeOutSec).toBe(0);
  });

  it("binds a shell to its parent's occurrence", () => {
    const base = chunked(8);
    const occurrence = {
      ...base,
      artifacts: { art: base.tracks.host! },
      occurrences: {
        a: { artifactId: "art", outputTrackId: "host", bakesMutes: true },
      },
    } as ProxyManifest;
    const slices = buildSchedule([timedRow(hole)], 0, 200, occurrence);
    expect(slices.length).toBeGreaterThan(2);
    expect(slices.every((s) => s.chunk.kind === "artifact")).toBe(true);
  });
});

describe("proxyClipsByTrack", () => {
  it("expands unclipped tracks present in the manifest and preserves clipped or moved lanes", () => {
    const base = manifest();
    const manifestWithTwo: ProxyManifest = {
      ...base,
      tracks: {
        ...base.tracks,
        guest: {
          ...base.tracks.host!,
          hash: "b".repeat(16),
          duration_sec: 45,
        },
      },
    };
    const project = {
      tracks: [
        { id: "host" } as never,
        { id: "guest" } as never,
        { id: "cleared", timeline_empty: true } as never,
        { id: "silent" } as never,
      ],
      clips: { tracks: {}, clip_count: 0 },
    };
    const expanded = proxyClipsByTrack(project, {
      ...manifestWithTwo,
      tracks: {
        ...manifestWithTwo.tracks,
        cleared: {
          ...base.tracks.host!,
          hash: "c".repeat(16),
          duration_sec: 30,
        },
      },
    });
    expect(expanded.host).toHaveLength(1);
    expect(expanded.host?.[0]).toMatchObject({
      track_id: "host",
      source_start: 0,
      source_end: 120,
      timeline_start: 0,
      timeline_end: 120,
    });
    expect(expanded.guest?.[0]).toMatchObject({
      track_id: "guest",
      timeline_end: 45,
    });
    expect(expanded.cleared).toBeUndefined();
    expect(expanded.silent).toBeUndefined();

    // A clip placed on another lane whose origin is `host` suppresses the implicit host clip.
    const moved = {
      tracks: project.tracks,
      clips: {
        tracks: {
          guest: [
            clip({ id: "m1", track_id: "guest", origin_track_id: "host" }),
          ],
        },
        clip_count: 1,
      },
    };
    const kept = proxyClipsByTrack(moved, manifestWithTwo);
    expect(kept).toBe(moved.clips.tracks);
  });
});

describe("buildSchedule plays a drifting clip at its rate (#5589)", () => {
  const PPM = 1000;
  const SCALE = 1 + PPM * 1e-6;
  const drifting = (partial: Partial<ClipRow> & Pick<ClipRow, "id">) =>
    clip({
      timing: {
        steps: [],
        method: "bleed_lag",
        micro_fade_ms: 0,
        drift_ppm: PPM,
      },
      timing_steps: 0,
      source_duration_sec: 120,
      ...partial,
    });

  it("schedules each chunk where its source plays on the timeline", () => {
    const slices = buildSchedule(
      [
        drifting({
          id: "a",
          source_start: 50,
          source_end: 70,
          timeline_start: 5,
          timeline_end: 5 + 20 * SCALE,
          fade_in_ms: 100,
          fade_out_ms: 200,
        }),
      ],
      0,
      100,
      manifest(),
    );
    expect(slices).toHaveLength(2);
    const [head, tail] = [at(slices, 0), at(slices, 1)];
    expect(head.whenTimelineSec).toBe(5);
    expect(head.durationSec).toBeCloseTo(10 * SCALE, 9);
    expect(tail.whenTimelineSec).toBeCloseTo(5 + 10 * SCALE, 9);
    expect(tail.durationSec).toBeCloseTo(10 * SCALE, 9);
    expect(head.envelope).toMatchObject({
      timeScale: SCALE,
      fadeInSec: expect.closeTo(0.1 * SCALE, 12),
      fadeOutSec: expect.closeTo(0.2 * SCALE, 12),
    });
  });

  it("reads a blending join's borrow from the source at the rate", () => {
    const join = {
      join_in_mode: "crossfade" as const,
      join_crossfade_ms: 200,
      join_borrow_sec: 0.1,
    };
    const slices = buildSchedule(
      [
        drifting({ id: "a", source_end: 2, timeline_end: 2 * SCALE }),
        drifting({
          id: "b",
          source_start: 4,
          source_end: 6,
          timeline_start: 2 * SCALE,
          timeline_end: 4 * SCALE,
          join_left_clip_id: "a",
          ...join,
        }),
      ],
      0,
      20,
      manifest(),
    );
    const left = at(slices, 0);
    const right = at(slices, 1);
    // 0.1 timeline seconds of borrow is 0.1 / rate seconds of the recording.
    expect(left.sourceEndSec).toBeCloseTo(2 + 0.1 / SCALE, 12);
    expect(left.whenTimelineSec + left.durationSec).toBeCloseTo(
      2 * SCALE + 0.1,
      12,
    );
    expect(right.sourceStartSec).toBeCloseTo(4 - 0.1 / SCALE, 12);
    expect(right.whenTimelineSec).toBeCloseTo(2 * SCALE - 0.1, 12);
  });

  it("leaves an undrifted clip's schedule without a rate", () => {
    const [slice] = buildSchedule([clip({ id: "a" })], 0, 20, manifest());
    expect(slice?.envelope.timeScale).toBeUndefined();
  });
});

describe("per-chunk identity", () => {
  const raw = (chunk_hashes?: unknown) => ({
    revision: "r",
    project_basis: { history_head_id: "h", render_hashes: {}, clips: {} },
    tracks: {
      host: {
        hash: "a".repeat(64),
        chunk_sec: 60,
        overlap_ms: 200,
        chunk_count: 2,
        duration_sec: 90,
        urls: ["/0", "/1"],
        chunk_hashes,
      },
    },
    artifacts: {},
    occurrences: {},
  });

  it("keys each chunk by its own hash and falls back to the artifact's", () => {
    const named = parseProxyManifest(raw(["b".repeat(64), "c".repeat(64)]));
    expect(manifestChunkRefs(named).map((ref) => ref.hash)).toEqual([
      "b".repeat(64),
      "c".repeat(64),
    ]);
    const plain = parseProxyManifest(raw(null));
    expect(manifestChunkRefs(plain).map((ref) => ref.hash)).toEqual([
      "a".repeat(64),
      "a".repeat(64),
    ]);
  });

  it("refuses a chunk hash list of the wrong length", () => {
    expect(() => parseProxyManifest(raw(["b".repeat(64)]))).toThrow(
      "Invalid proxy chunk descriptor",
    );
  });
});

describe("proxyBasisKey and proxyArtifactKey collision safety", () => {
  it("never collides across delimiter characters, empty strings, or null vs string 'null'", () => {
    const baseClip = {
      track_id: "a|b:1",
      origin_track_id: "c",
      source_id: null as string | null,
      source_start: 0,
      source_end: 1,
      timeline_start: 0,
      timeline_end: 1,
    };
    const variants = [
      proxyBasisKey({
        history_head_id: "h",
        render_hashes: { "t|1": "x:y", t2: "z" },
        clips: { c1: baseClip },
      }),
      proxyBasisKey({
        history_head_id: "h",
        render_hashes: { t: "1|x:y", t2: "z" },
        clips: { c1: baseClip },
      }),
      proxyBasisKey({
        history_head_id: "h",
        render_hashes: { "t|1": "x:y", t2: "z" },
        clips: { c1: { ...baseClip, source_id: "_" } },
      }),
      proxyBasisKey({
        history_head_id: "h",
        render_hashes: { "t|1": "x:y", t2: "z" },
        clips: { c1: { ...baseClip, source_id: "null" } },
      }),
      proxyBasisKey({
        history_head_id: "h",
        render_hashes: { "t|1": "x:y", t2: "z" },
        clips: { c1: { ...baseClip, source_id: "" } },
      }),
      proxyBasisKey({
        history_head_id: "h",
        render_hashes: { "t|1": "x:y", t2: "z" },
        clips: {
          c1: { ...baseClip, track_id: "a", origin_track_id: "b:1|c" },
        },
      }),
    ];
    expect(new Set(variants).size).toBe(variants.length);

    // -0 and 0 produce the same key (matching JSON.stringify semantics)
    expect(
      proxyBasisKey({
        history_head_id: "h",
        render_hashes: {},
        clips: { c1: { ...baseClip, source_start: -0 } },
      }),
    ).toBe(
      proxyBasisKey({
        history_head_id: "h",
        render_hashes: {},
        clips: { c1: { ...baseClip, source_start: 0 } },
      }),
    );

    // Insertion order does not affect keys
    expect(
      proxyBasisKey({
        history_head_id: "h",
        render_hashes: { b: "2", a: "1" },
        clips: {
          z: baseClip,
          a: { ...baseClip, track_id: "other" },
        },
      }),
    ).toBe(
      proxyBasisKey({
        history_head_id: "h",
        render_hashes: { a: "1", b: "2" },
        clips: {
          a: { ...baseClip, track_id: "other" },
          z: baseClip,
        },
      }),
    );

    expect(
      proxyArtifactKey({
        history_head_id: "h",
        render_hashes: { "a|1": "b", c: "d" },
        clips: {},
      }),
    ).not.toBe(
      proxyArtifactKey({
        history_head_id: "h",
        render_hashes: { a: "1|b", c: "d" },
        clips: {},
      }),
    );
  });
});

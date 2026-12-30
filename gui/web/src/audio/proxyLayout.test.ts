import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  clipRow,
  descriptor,
  manifestOf,
  PARITY_SCENARIOS,
} from "../test/proxyFixtures";
import { SRC_ROOT, srcRelative, walkTsFiles } from "../test/sourceFiles";
import { dbToLinear, trackIsAudible, trackOutputGainDb } from "../utils/audio";
import { effectiveGainAt, gainBreakpoints } from "./gainCurve";
import {
  buildProxyLayout,
  type ProxyLayoutInput,
  pinEnvelope,
  proxyBounds,
  proxyTrackGains,
  SegmentIdInterner,
} from "./proxyLayout";
import {
  buildSchedule,
  chunkFileStartSec,
  type ScheduledSlice,
} from "./proxyMath";
import type { TransportTrackGainInput } from "./transport/transportPlan";
import { isValidSegment } from "./transport/transportProtocol";

const SR = 48000;

function envAt(env: Float64Array, frame: number): number {
  for (let i = 1; i < env.length / 2; i++) {
    const f1 = env[2 * i] as number;
    if (frame <= f1) {
      const f0 = env[2 * i - 2] as number;
      const g0 = env[2 * i - 1] as number;
      const g1 = env[2 * i + 1] as number;
      return f1 === f0 ? g1 : g0 + ((g1 - g0) * (frame - f0)) / (f1 - f0);
    }
  }
  return env[env.length - 1] as number;
}

function inputOf(
  scenario: (typeof PARITY_SCENARIOS)[number],
  over: Partial<ProxyLayoutInput> = {},
): ProxyLayoutInput {
  return {
    manifest: scenario.manifest,
    clipsByTrack: scenario.clipsByTrack,
    tracks: scenario.tracks,
    volumeByTrack: scenario.volumeByTrack,
    durationSec: Number.POSITIVE_INFINITY,
    playUntilSec: null,
    ...over,
  };
}

function slicesOf(input: ProxyLayoutInput): ScheduledSlice[] {
  return Object.values(input.clipsByTrack).flatMap((clips) =>
    buildSchedule(
      clips,
      Number.NEGATIVE_INFINITY,
      Number.POSITIVE_INFINITY,
      input.manifest,
      input.volumeByTrack,
    ),
  );
}

describe.each(PARITY_SCENARIOS)("proxy layout: $name", (scenario) => {
  const input = inputOf(scenario);
  const built = buildProxyLayout(input, SR, new SegmentIdInterner());
  const known = new Set(scenario.tracks.map((t) => t.id));
  const slices = slicesOf(input).filter((s) => known.has(s.outputTrackId));
  const segments = built.layout.tracks.flatMap((t) => t.segments);
  const ordered = built.layout.tracks.flatMap((t) =>
    slices.filter((s) => s.outputTrackId === t.id),
  );

  it("builds a layout without a missing error", () => {
    expect(built.missing).toBeNull();
    expect(segments).toHaveLength(slices.length);
    expect(built.layout.tracks.map((t) => t.id)).toEqual(
      scenario.tracks.map((t) => t.id),
    );
  });

  it("emits segments the transport accepts, on mono tracks", () => {
    for (const seg of segments) {
      expect(isValidSegment(seg)).toBe(true);
      expect(seg.channels).toBe(1);
      expect(Number.isInteger(seg.startFrame)).toBe(true);
      expect(Number.isInteger(seg.endFrame)).toBe(true);
    }
  });

  it("keeps the table in step with the layout", () => {
    expect(built.table.size).toBe(segments.length);
    for (const seg of segments) {
      const source = built.table.get(seg.id);
      expect(source?.startFrame).toBe(seg.startFrame);
      expect(source?.endFrame).toBe(seg.endFrame);
      expect(
        (source?.startFrame ?? 0) - (source?.pcmStartFrame ?? 0),
      ).toBeGreaterThanOrEqual(0);
    }
  });

  it("places the pieces of one clip on exact seams with one source mapping", () => {
    const mapping = new Map<ScheduledSlice["envelope"], number>();
    let previous: { slice: ScheduledSlice; end: number } | null = null;
    let cursor = 0;
    for (const track of built.layout.tracks) {
      previous = null;
      for (const seg of track.segments) {
        const slice = ordered[cursor++] as ScheduledSlice;
        const source = built.table.get(seg.id);
        const desc =
          scenario.manifest.tracks[slice.chunk.artifactId] ??
          scenario.manifest.artifacts[slice.chunk.artifactId];
        const shift =
          (source?.pcmStartFrame ?? 0) -
          Math.round(
            chunkFileStartSec(
              slice.chunk.index,
              desc?.chunk_sec ?? 0,
              desc?.overlap_ms ?? 0,
            ) * SR,
          );
        const seen = mapping.get(slice.envelope);
        if (seen !== undefined) expect(shift).toBe(seen);
        mapping.set(slice.envelope, shift);
        if (previous && previous.slice.envelope === slice.envelope)
          expect(seg.startFrame).toBe(previous.end);
        previous = { slice, end: seg.endFrame };
      }
    }
  });

  it("puts the envelope ends on the segment bounds and follows the gain curve", () => {
    let cursor = 0;
    for (const track of built.layout.tracks)
      for (const seg of track.segments) {
        const slice = ordered[cursor++] as ScheduledSlice;
        expect(seg.env[0]).toBe(seg.startFrame);
        expect(seg.env[seg.env.length - 2]).toBe(seg.endFrame);
        if (!scenario.aligned) continue;
        const from = seg.startFrame / SR;
        const to = seg.endFrame / SR;
        const env = slice.envelope;
        const points = [
          from,
          ...gainBreakpoints(env.volume, env, from, to),
          to,
        ];
        for (const t of points)
          expect(
            Math.abs(
              envAt(seg.env, t * SR) - effectiveGainAt(env.volume, env, t),
            ),
          ).toBeLessThanOrEqual(1e-6);
        for (let i = 0; i < points.length - 1; i++) {
          const a = points[i] as number;
          const b = points[i + 1] as number;
          const ga = effectiveGainAt(env.volume, env, a);
          const gb = effectiveGainAt(env.volume, env, b);
          for (let t = Math.ceil(a * 1000); t / 1000 < b; t++) {
            const ramp =
              b === a ? gb : ga + ((gb - ga) * (t / 1000 - a)) / (b - a);
            expect(
              Math.abs(envAt(seg.env, (t / 1000) * SR) - ramp),
            ).toBeLessThanOrEqual(1e-6);
          }
        }
      }
  });
});

describe("pinEnvelope", () => {
  it("pins the ends and keeps interior frames inside them in order", () => {
    const env = Float64Array.from([
      10.0000001, 0, 9.999999999, 1, 20, 1, 30.000000001, 0.5, 29.9, 0,
    ]);
    pinEnvelope(env, 10, 30);
    expect(Array.from(env).filter((_, i) => i % 2 === 0)).toEqual([
      10, 10, 20, 30, 30,
    ]);
    expect(
      isValidSegment({
        id: 1,
        startFrame: 10,
        endFrame: 30,
        channels: 1,
        env,
      }),
    ).toBe(true);
  });

  it.each([44100, 22050, 8000])(
    "emits valid segments for every scenario at %i Hz",
    (rate) => {
      for (const scenario of PARITY_SCENARIOS) {
        const built = buildProxyLayout(
          inputOf(scenario),
          rate,
          new SegmentIdInterner(),
        );
        for (const track of built.layout.tracks)
          for (const seg of track.segments) {
            expect(isValidSegment(seg)).toBe(true);
            expect(seg.env[0]).toBe(seg.startFrame);
            expect(seg.env[seg.env.length - 2]).toBe(seg.endFrame);
          }
      }
    },
  );
});

describe("proxyTrackGains", () => {
  const tracks: TransportTrackGainInput[] = [
    { id: "a", gain_db: -2, fader_db: -4, muted: false },
    { id: "b", gain_db: 0, muted: true },
    { id: "c", gain_db: 3, fader_db: 1.5, muted: false },
    { id: "d", gain_db: -80, muted: false },
  ];

  it("matches the audible rule for every mute and solo combination", () => {
    const flags = [false, true];
    for (const m of flags)
      for (const s of flags)
        for (const l of flags) {
          const listen = { c: m, a: l };
          const solo = { c: s, b: l };
          const got = proxyTrackGains(tracks, listen, solo);
          for (const t of tracks)
            expect(got[t.id]).toBe(
              trackIsAudible(t.id, t.muted, listen, solo)
                ? dbToLinear(trackOutputGainDb(t))
                : 0,
            );
        }
  });

  it("keys by id and turns a non-finite gain into silence", () => {
    const got = proxyTrackGains(
      [
        { id: "x", gain_db: Number.NaN, muted: false },
        { id: "y", gain_db: 0, muted: false },
      ],
      {},
      {},
    );
    expect(got).toEqual({ x: 0, y: 1 });
  });
});

describe("proxyBounds", () => {
  const clips = {
    host: [clipRow({ id: "a", timeline_end: 7 })],
    guest: [clipRow({ id: "b", track_id: "guest", timeline_end: 9 })],
  };

  it("ends at the later of the duration and the last clip", () => {
    expect(proxyBounds(12, null, clips)).toEqual({
      startSec: 0,
      endSec: 12,
      episodeEndSec: 12,
    });
    expect(proxyBounds(3, null, clips).endSec).toBe(9);
  });

  it("takes playUntilSec when it is earlier and ignores one that is later or not finite", () => {
    expect(proxyBounds(12, 5, clips)).toMatchObject({
      endSec: 5,
      episodeEndSec: 12,
    });
    expect(proxyBounds(12, 40, clips).endSec).toBe(12);
    expect(proxyBounds(12, Number.POSITIVE_INFINITY, clips).endSec).toBe(12);
    expect(proxyBounds(12, -3, clips).endSec).toBe(0);
  });

  it("ends an unknown duration at the last clip end", () => {
    for (const unknown of [Number.POSITIVE_INFINITY, Number.NaN])
      expect(proxyBounds(unknown, null, clips)).toEqual({
        startSec: 0,
        endSec: 9,
        episodeEndSec: 9,
      });
  });

  it("is zero without clips or duration", () => {
    expect(proxyBounds(Number.POSITIVE_INFINITY, null, {}).endSec).toBe(0);
    expect(proxyBounds(Number.NaN, null, { host: [] }).endSec).toBe(0);
  });
});

describe("proxy layout bounds and missing chunks", () => {
  const manifest = manifestOf({ host: descriptor("mmmm", 4, 200, 3) });
  const base: ProxyLayoutInput = {
    manifest,
    clipsByTrack: {
      host: [clipRow({ id: "a", source_end: 12, timeline_end: 12 })],
    },
    tracks: [{ id: "host", gain_db: 0, muted: false }],
    durationSec: Number.POSITIVE_INFINITY,
    playUntilSec: null,
  };
  const build = (over: Partial<ProxyLayoutInput> = {}) =>
    buildProxyLayout({ ...base, ...over }, SR, new SegmentIdInterner());

  it("always yields bounds the transport accepts", () => {
    const cases: Partial<ProxyLayoutInput>[] = [
      {},
      { durationSec: Number.NaN },
      { playUntilSec: 5 },
      { playUntilSec: Number.NaN },
      { clipsByTrack: {} },
      { clipsByTrack: {}, durationSec: 0 },
    ];
    for (const over of cases) {
      const { bounds } = build(over);
      expect(bounds.startSec).toBe(0);
      expect(Number.isFinite(bounds.endSec)).toBe(true);
      expect(bounds.endSec).toBeGreaterThanOrEqual(0);
    }
  });

  it("builds nothing but valid empty tracks without clips", () => {
    const out = build({ clipsByTrack: {} });
    expect(out.layout.tracks).toEqual([{ id: "host", segments: [] }]);
    expect(out.bounds.endSec).toBe(0);
    expect(out.missing).toBeNull();
  });

  it("keeps every segment of the episode for an audition end and bounds playback only", () => {
    const out = build({ playUntilSec: 6 });
    const segs = out.layout.tracks[0]?.segments ?? [];
    expect(segs.map((s) => [s.startFrame, s.endFrame])).toEqual([
      [0, 4 * SR],
      [4 * SR, 8 * SR],
      [8 * SR, 12 * SR],
    ]);
    expect(out.bounds.endSec).toBe(6);
    expect(out.episodeEndSec).toBe(12);
    expect(build({ playUntilSec: 4 }).layout.tracks[0]?.segments).toHaveLength(
      3,
    );
    expect(build({ durationSec: 3 }).layout.tracks[0]?.segments).toHaveLength(
      3,
    );
  });

  it("keeps ids when only playUntilSec moves", () => {
    const ids = new SegmentIdInterner();
    const a = buildProxyLayout({ ...base, playUntilSec: 6 }, SR, ids);
    const b = buildProxyLayout({ ...base, playUntilSec: 7 }, SR, ids);
    const idsOf = (l: typeof a) =>
      l.layout.tracks[0]?.segments.map((s) => s.id);
    expect(idsOf(a)).toEqual(idsOf(b));
  });

  it("keeps ids when playUntilSec crosses a segment and back", () => {
    const ids = new SegmentIdInterner();
    const builds = [null, 6, 10, null].map((playUntilSec) =>
      buildProxyLayout({ ...base, playUntilSec }, SR, ids),
    );
    const byStart = (l: (typeof builds)[number]) =>
      new Map(
        (l.layout.tracks[0]?.segments ?? []).map((s) => [s.startFrame, s.id]),
      );
    const [full, six, ten, again] = builds.map(byStart);
    const third = 8 * SR;
    expect(full?.get(third)).toBeDefined();
    expect(six?.get(third)).toBe(full?.get(third));
    expect(builds[1]?.table.size).toBe(3);
    expect(ten?.get(third)).toBe(full?.get(third));
    expect(again?.get(third)).toBe(full?.get(third));
    for (const start of [0, 4 * SR]) {
      const id = full?.get(start);
      expect(id).toBeDefined();
      for (const m of [six, ten, again]) expect(m?.get(start)).toBe(id);
    }
  });

  it("reports a missing chunk and still lays out the rest", () => {
    const short = manifestOf({ host: descriptor("mmmm", 4, 200, 2) });
    const out = build({ manifest: short });
    expect(out.missing).toBeInstanceOf(Error);
    expect(out.layout.tracks[0]?.segments).toHaveLength(2);
    expect(out.bounds.endSec).toBe(12);
  });

  it("reports a missing descriptor and keeps the other tracks", () => {
    const out = buildProxyLayout(
      {
        ...base,
        clipsByTrack: {
          host: base.clipsByTrack.host as never,
          guest: [clipRow({ id: "g", track_id: "guest", timeline_end: 3 })],
        },
        tracks: [
          { id: "host", gain_db: 0, muted: false },
          { id: "guest", gain_db: 0, muted: false },
        ],
      },
      SR,
      new SegmentIdInterner(),
    );
    expect(out.missing?.message).toMatch(/descriptor/);
    expect(out.layout.tracks[0]?.segments).toHaveLength(3);
    expect(out.layout.tracks[1]?.segments).toEqual([]);
  });
});

describe("segment ids", () => {
  const manifest = manifestOf({
    host: descriptor("nnnn", 4, 200, 4),
    guest: descriptor("oooo", 4, 200, 4),
  });
  const tracks: TransportTrackGainInput[] = [
    { id: "host", gain_db: 0, muted: false },
    { id: "guest", gain_db: 0, muted: false },
  ];
  const a = clipRow({ id: "a", source_end: 6, timeline_end: 6 });
  const b = clipRow({
    id: "b",
    source_start: 8,
    source_end: 12,
    timeline_start: 8,
    timeline_end: 12,
  });
  const input = (over: Partial<ProxyLayoutInput> = {}): ProxyLayoutInput => ({
    manifest,
    clipsByTrack: { host: [a, b] },
    tracks,
    durationSec: 20,
    playUntilSec: null,
    ...over,
  });
  const idsOf = (l: ReturnType<typeof buildProxyLayout>, trackId = "host") =>
    (l.layout.tracks.find((t) => t.id === trackId)?.segments ?? []).map(
      (s) => s.id,
    );

  it("repeats on an identical rebuild", () => {
    const ids = new SegmentIdInterner();
    const one = buildProxyLayout(input(), SR, ids);
    const two = buildProxyLayout(input(), SR, ids);
    expect(idsOf(two)).toEqual(idsOf(one));
    expect(new Set(idsOf(one)).size).toBe(idsOf(one).length);
  });

  it("survives a JSON round trip of the snapshot", () => {
    const ids = new SegmentIdInterner();
    const one = buildProxyLayout(input(), SR, ids);
    const copy = JSON.parse(JSON.stringify(input())) as ProxyLayoutInput;
    expect(idsOf(buildProxyLayout(copy, SR, ids))).toEqual(idsOf(one));
  });

  it("is not changed by volume, fade, gain, mute, solo or order edits", () => {
    const ids = new SegmentIdInterner();
    const one = buildProxyLayout(input(), SR, ids);
    const edited = input({
      clipsByTrack: {
        host: [
          {
            ...b,
            fade_in_ms: 300,
            gain_db: -6,
            mute_regions: [{ start_s: 9, end_s: 10 }],
          },
          { ...a, fade_out_ms: 100 },
        ],
      },
      volumeByTrack: { host: [{ time: 1, value: 0.5 }] },
      tracks: [
        { id: "host", gain_db: -9, fader_db: 3, muted: true },
        { id: "guest", gain_db: 0, muted: false },
      ],
    });
    const two = buildProxyLayout(edited, SR, ids);
    expect([...idsOf(two)].sort((a, b) => a - b)).toEqual(
      [...idsOf(one)].sort((a, b) => a - b),
    );
    expect(two.layout.tracks[0]?.segments[0]?.env).not.toEqual(
      one.layout.tracks[0]?.segments[0]?.env,
    );
  });

  it("changes only the ids of a clip that moves or is trimmed", () => {
    const ids = new SegmentIdInterner();
    const one = buildProxyLayout(input(), SR, ids);
    const moved = buildProxyLayout(
      input({
        clipsByTrack: {
          host: [a, { ...b, timeline_start: 9, timeline_end: 13 }],
        },
      }),
      SR,
      ids,
    );
    const trimmed = buildProxyLayout(
      input({
        clipsByTrack: { host: [a, { ...b, source_end: 11, timeline_end: 11 }] },
      }),
      SR,
      ids,
    );
    const aIds = idsOf(one).slice(0, 2);
    for (const other of [moved, trimmed]) {
      expect(idsOf(other).slice(0, 2)).toEqual(aIds);
      expect(
        idsOf(other)
          .slice(2)
          .some((id) => idsOf(one).includes(id)),
      ).toBe(false);
    }
  });

  it("gives stacked duplicates and one chunk on two tracks distinct ids", () => {
    const ids = new SegmentIdInterner();
    const stacked = buildProxyLayout(
      input({ clipsByTrack: { host: [a, { ...a, id: "a2" }] } }),
      SR,
      ids,
    );
    expect(new Set(idsOf(stacked)).size).toBe(idsOf(stacked).length);
    expect(idsOf(stacked)).toHaveLength(4);
    const both = buildProxyLayout(
      input({
        clipsByTrack: {
          host: [a],
          guest: [
            { ...a, id: "ga", track_id: "guest", origin_track_id: "host" },
          ],
        },
      }),
      SR,
      new SegmentIdInterner(),
    );
    const all = [...idsOf(both), ...idsOf(both, "guest")];
    expect(all).toHaveLength(4);
    expect(new Set(all).size).toBe(4);
    const chunks = [...both.table.values()].map((s) => s.chunkKey);
    expect(new Set(chunks).size).toBe(2);
  });

  it("keeps the ids of a stacked duplicate when its twin is deleted", () => {
    const ids = new SegmentIdInterner();
    const stacked = buildProxyLayout(
      input({ clipsByTrack: { host: [a, { ...a, id: "a2" }] } }),
      SR,
      ids,
    );
    const single = buildProxyLayout(
      input({ clipsByTrack: { host: [a] } }),
      SR,
      ids,
    );
    expect(idsOf(single).every((id) => idsOf(stacked).includes(id))).toBe(true);
  });

  it("never issues an id again once retainOnly has dropped it", () => {
    const ids = new SegmentIdInterner();
    const one = buildProxyLayout(input(), SR, ids);
    buildProxyLayout(input({ clipsByTrack: { host: [b] } }), SR, ids);
    const back = buildProxyLayout(input(), SR, ids);
    const first = new Set(idsOf(one));
    const reissued = idsOf(back).filter((id) => first.has(id));
    expect(reissued).toHaveLength(1);
    expect(Math.max(...idsOf(back))).toBeGreaterThan(Math.max(...first));
    expect(ids.size).toBe(idsOf(back).length);
  });

  it("changes ids when the chunk is re-rendered", () => {
    const ids = new SegmentIdInterner();
    const one = buildProxyLayout(input(), SR, ids);
    const again = buildProxyLayout(
      input({ manifest: manifestOf({ host: descriptor("pppp", 4, 200, 4) }) }),
      SR,
      ids,
    );
    expect(idsOf(again).some((id) => idsOf(one).includes(id))).toBe(false);
  });
});

describe("production importers", () => {
  it("are the engine alone", () => {
    const importers = walkTsFiles(SRC_ROOT)
      .filter((file) => !/\.test\.tsx?$/.test(file))
      .filter((file) => !srcRelative(file).startsWith("test/"))
      .filter(
        (file) =>
          ![
            "audio/proxyLayout.ts",
            "audio/chunkSupplier.ts",
            "audio/proxyEngine.ts",
          ].includes(srcRelative(file)),
      )
      .filter((file) =>
        /from "[./]*(?:[\w/]*\/)?(proxyLayout|chunkSupplier)"/.test(
          readFileSync(file, "utf8"),
        ),
      )
      .map(srcRelative);
    expect(importers).toEqual([]);
  });
});

describe("a drifting clip's segment (#5589)", () => {
  const layoutAt = (ppm: number, ids: SegmentIdInterner) =>
    buildProxyLayout(
      {
        manifest: manifestOf({ host: descriptor("dddd", 4, 200, 1) }),
        clipsByTrack: {
          host: [
            clipRow({
              id: "c",
              source_end: 1,
              timeline_end: 1 + ppm * 1e-6,
              timing: {
                steps: [],
                method: "bleed_lag",
                micro_fade_ms: 0,
                drift_ppm: ppm,
              },
              timing_steps: 0,
            }),
          ],
        },
        tracks: [{ id: "host", gain_db: 0, muted: false }],
        durationSec: Number.POSITIVE_INFINITY,
        playUntilSec: null,
      },
      8000,
      ids,
    );

  it("gets a new id when only its rate changes", () => {
    const ids = new SegmentIdInterner();
    const [before] = [...layoutAt(1000, ids).table.values()];
    const [after] = [...layoutAt(1004, ids).table.values()];
    // Both rates end on frame 8008, so only the rate tells the samples apart.
    expect(after?.endFrame).toBe(before?.endFrame);
    expect(after?.segmentId).not.toBe(before?.segmentId);
  });

  it("keeps an undrifted segment free of a rate", () => {
    const [seg] = [...layoutAt(0, new SegmentIdInterner()).table.values()];
    expect(seg?.drift).toBeUndefined();
  });
});

describe("fast segment key collision safety", () => {
  it("never collides when track ids contain delimiters like | or :", () => {
    const ids = new SegmentIdInterner();
    const manifest = manifestOf({
      "a|1:b": descriptor("aaaa", 4, 200, 1),
      a: descriptor("bbbb", 4, 200, 1),
    });
    const built = buildProxyLayout(
      {
        manifest,
        clipsByTrack: {
          "a|1:b": [clipRow({ id: "c1", track_id: "a|1:b", timeline_end: 4 })],
          a: [clipRow({ id: "c2", track_id: "a", timeline_end: 4 })],
        },
        tracks: [
          { id: "a|1:b", gain_db: 0, muted: false },
          { id: "a", gain_db: 0, muted: false },
        ],
        durationSec: 10,
        playUntilSec: null,
      },
      SR,
      ids,
    );
    const segIds = built.layout.tracks.flatMap((t) =>
      t.segments.map((s) => s.id),
    );
    expect(segIds).toHaveLength(2);
    expect(new Set(segIds).size).toBe(2);
  });
});

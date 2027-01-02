import { renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import {
  type AutomaticMuteSpan,
  automaticGainAt,
  type ClipFade,
  effectiveGainAt,
  evaluateGainAtTimes,
  gainBreakpoints,
  type MuteRegionLike,
  type MuteSpan,
  muteGainAt,
  muteSpansOf,
  type VolumePoint,
} from "../audio/gainCurve";
import { buildProxyLayout, SegmentIdInterner } from "../audio/proxyLayout";
import { compileEnvelope } from "../audio/transport/transportPlan";
import { type CutSeam, keepPlanFor, keepPlanForSeams } from "../edit/seam";
import type { FindHit, ScriptTurn } from "../system/scriptPieces";
import { useScriptTurnModel } from "../system/useScriptTurnModel";
import { clipRow, sampleTrack } from "../test/fixtures";
import type { AppliedEditRecord } from "../types/project";
import { clipGainDips, clipGainDipsInWindow } from "./clipGainOverlay";

const MUTE_FADE_MS = 5;
const TOUCH_SEC = 1e-6;

function referenceMuteSpansOf(
  regions: readonly MuteRegionLike[] | undefined,
): MuteSpan[] {
  if (!regions?.length) return [];
  const sorted = [...regions]
    .sort((a, b) => a.start_s - b.start_s || a.end_s - b.end_s)
    .map((region) => ({
      start: region.start_s,
      end: region.end_s,
      fadeOutSec: (region.fade_out_ms ?? MUTE_FADE_MS) / 1000,
      fadeInSec: (region.fade_in_ms ?? MUTE_FADE_MS) / 1000,
      gain: region.gain_db == null ? 0 : Math.pow(10, region.gain_db / 20),
    }));
  const startsAs = new Map<string, number>();
  const endsAs = new Map<string, number>();
  for (const { start, end, fadeOutSec, fadeInSec, gain } of sorted) {
    if (!startsAs.has(`${start} ${gain}`))
      startsAs.set(`${start} ${gain}`, fadeOutSec);
    if (!endsAs.has(`${end} ${gain}`)) endsAs.set(`${end} ${gain}`, fadeInSec);
  }
  const edges = [
    ...new Set(sorted.flatMap(({ start, end }) => [start, end])),
  ].sort((a, b) => a - b);
  const held: { start: number; end: number; gain: number }[] = [];
  let active: typeof sorted = [];
  let begun = 0;
  for (const [index, start] of edges.entries()) {
    const end = edges[index + 1];
    if (end === undefined) break;
    while (begun < sorted.length && sorted[begun]!.start <= start)
      active.push(sorted[begun++]!);
    active = active.filter((region) => region.end > start);
    if (!active.length) continue;
    const gain = Math.min(...active.map((region) => region.gain));
    const last = held.at(-1);
    if (last?.gain === gain && start - last.end <= TOUCH_SEC) last.end = end;
    else held.push({ start, end, gain });
  }
  return held.map((span, index) => {
    const { start, end, gain } = span;
    const left = held[index - 1];
    const right = held[index + 1];
    const before = left && start - left.end <= TOUCH_SEC ? left.gain : 1;
    const after = right && right.start - end <= TOUCH_SEC ? right.gain : 1;
    return {
      ...span,
      before,
      after,
      fadeOutSec: before > gain ? (startsAs.get(`${start} ${gain}`) ?? 0) : 0,
      fadeInSec: after > gain ? (endsAs.get(`${end} ${gain}`) ?? 0) : 0,
    };
  });
}

function referenceAutomaticGainAt(
  spans: readonly AutomaticMuteSpan[],
  sec: number,
): number {
  let gain = 1;
  for (const { start, end, fadeOutSec, fadeInSec } of spans) {
    let fall = start + fadeOutSec;
    let rise = end - fadeInSec;
    if (fall > rise) {
      fall = start;
      rise = end;
    }
    let value = 1;
    if (sec >= start && sec < end) {
      if (sec < fall) value = (fall - sec) / (fall - start);
      else if (sec < rise) value = 0;
      else value = (sec - rise) / (end - rise);
    }
    gain = Math.min(gain, value);
  }
  return gain;
}

function referenceMuteGainAt(spans: readonly MuteSpan[], sec: number): number {
  let span: MuteSpan | undefined;
  for (const candidate of spans) if (candidate.start <= sec) span = candidate;
  if (!span || sec > span.end) return 1;
  const { start, end, fadeOutSec, fadeInSec, before, after } = span;
  const floor = span.gain;
  if (fadeOutSec + fadeInSec > end - start + 1e-6) return sec < end ? floor : 1;
  if (fadeOutSec > 0 && sec <= start + fadeOutSec)
    return before - ((before - floor) * (sec - start)) / fadeOutSec;
  if (sec <= end - fadeInSec) return floor;
  return fadeInSec > 0
    ? floor + ((after - floor) * (sec - (end - fadeInSec))) / fadeInSec
    : 1;
}

function referenceKeepPlanForSeams(
  seams: readonly CutSeam[],
  audience: "host" | "guest",
) {
  let keep = seams.filter(
    (seam) =>
      seam.records.length > 0 &&
      !seam.records.some((record) => record.restore.state === "history_only"),
  );
  for (;;) {
    const ids = new Set(keep.flatMap((seam) => seam.records.map((r) => r.id)));
    const next = keep.filter((seam) =>
      seam.records.every(
        (record) =>
          record.restore.state !== "blocked" ||
          (record.restore.blocked_by.length > 0 &&
            record.restore.blocked_by.every((id) => ids.has(id))),
      ),
    );
    if (next.length === keep.length) break;
    keep = next;
  }
  if (keep.length > 0) {
    const plan = keepPlanFor(
      keep.flatMap((seam) => seam.records),
      audience,
    );
    if (plan.kind === "restore") {
      return {
        ...plan,
        restored: keep,
        skipped: seams.filter((seam) => !keep.includes(seam)),
      };
    }
    return plan;
  }
  const fallback = keepPlanFor(
    seams.find((seam) => seam.records.length > 0)?.records ?? [],
    audience,
  );
  return fallback.kind === "disabled"
    ? fallback
    : {
        kind: "disabled" as const,
        reason: "Undo in History",
        openHistory: true,
      };
}

function mkTurn(id: string, speakerId: string, indices: number[]): ScriptTurn {
  return {
    id,
    speakerId,
    speaker: { name: speakerId, colorIndex: 0 },
    time: "0:00",
    words: indices.map((index) => ({
      index,
      key: `${speakerId}::${index}`,
      text: `w${index}`,
    })),
  };
}

describe("Round 15 FE perf & parity (#7637)", () => {
  it("muteSpansOf matches reference across overlaps, touching spans, zero-length, -0, and NaN", () => {
    const overlapping: MuteRegionLike[] = [
      { start_s: 10, end_s: 14, gain_db: -12, fade_out_ms: 10, fade_in_ms: 8 },
      { start_s: 11, end_s: 13, gain_db: null, fade_out_ms: 5, fade_in_ms: 5 },
      { start_s: 14, end_s: 16, gain_db: -12, fade_out_ms: 4, fade_in_ms: 6 },
      {
        start_s: 16 + 5e-7,
        end_s: 18,
        gain_db: -12,
        fade_out_ms: 3,
        fade_in_ms: 7,
      },
      { start_s: 5, end_s: 5, gain_db: null },
      { start_s: -0, end_s: 1, gain_db: -6 },
      { start_s: 2, end_s: 4, gain_db: -18 },
      { start_s: 2.5, end_s: 3.5, gain_db: -6 },
    ];
    expect(muteSpansOf(overlapping)).toEqual(referenceMuteSpansOf(overlapping));

    const nanRegions: MuteRegionLike[] = [
      { start_s: 1, end_s: 2, gain_db: -10 },
      { start_s: Number.NaN, end_s: 3, gain_db: null },
      { start_s: 4, end_s: 5, gain_db: Number.NaN },
    ];
    expect(muteSpansOf(nanRegions)).toEqual(referenceMuteSpansOf(nanRegions));
  });

  it("muteGainAt, automaticGainAt, gainBreakpoints, and evaluateGainAtTimes match reference", () => {
    const regions: MuteRegionLike[] = Array.from({ length: 40 }, (_, i) => ({
      start_s: i * 3 + (i % 3 === 0 ? 0.5 : 0),
      end_s: i * 3 + 1.8,
      gain_db: i % 2 === 0 ? null : -18,
      fade_out_ms: 6,
      fade_in_ms: 8,
    }));
    const mutes = muteSpansOf(regions);
    const autoSpans: AutomaticMuteSpan[] = Array.from(
      { length: 40 },
      (_, i) => ({
        start: i * 3 + 0.4,
        end: i * 3 + 2.4,
        fadeOutSec: 0.005,
        fadeInSec: 0.005,
      }),
    );

    const probes = [
      -1,
      0,
      0.002,
      0.5,
      1.799,
      1.8,
      1.801,
      5.0,
      12.1,
      45.402,
      118.8,
      200,
      Number.NaN,
      Number.POSITIVE_INFINITY,
    ];
    for (const sec of probes) {
      expect(
        Object.is(muteGainAt(mutes, sec), referenceMuteGainAt(mutes, sec)),
      ).toBe(true);
      expect(
        Object.is(
          automaticGainAt(autoSpans, sec),
          referenceAutomaticGainAt(autoSpans, sec),
        ),
      ).toBe(true);
    }

    // Unsorted MuteSpan[] fallback parity
    const unsortedMutes: MuteSpan[] = [...mutes].reverse();
    for (const sec of probes) {
      expect(muteGainAt(unsortedMutes, sec)).toBe(
        referenceMuteGainAt(unsortedMutes, sec),
      );
    }

    // NaN fade inside AutomaticMuteSpan
    const nanAuto: AutomaticMuteSpan[] = [
      ...autoSpans,
      { start: 10, end: 11, fadeOutSec: Number.NaN, fadeInSec: 0.005 },
      { start: 20, end: 21, fadeOutSec: 0.005, fadeInSec: Number.NaN },
    ];
    for (const sec of [0, 10.5, 20.5]) {
      expect(
        Object.is(
          automaticGainAt(nanAuto, sec),
          referenceAutomaticGainAt(nanAuto, sec),
        ),
      ).toBe(true);
    }

    // Drifting clip + step-hold volume envelope + breakpoints + evaluateGainAtTimes
    const volume: VolumePoint[] = Array.from({ length: 30 }, (_, i) => ({
      time: i === 10 ? 20 : i * 2,
      value: 0.4 + (i % 4) * 0.15,
    }));
    volume.sort((a, b) => a.time - b.time);
    const clip: ClipFade = {
      timelineStartSec: 10,
      timelineEndSec: 130,
      sourceStartSec: 5,
      fadeInSec: 0.3,
      fadeOutSec: 0.4,
      fadeInCurve: "equal_power",
      fadeOutCurve: "s",
      mute: mutes,
      automaticMute: autoSpans,
      gainLinear: 0.75,
      timeScale: 1.0005,
    };

    const bps = gainBreakpoints(volume, clip, 25, 45);
    const times = [25, ...bps, 45];
    const batch = evaluateGainAtTimes(volume, clip, times);
    for (let i = 0; i < times.length; i += 1) {
      expect(batch[i]).toBe(effectiveGainAt(volume, clip, times[i]!));
    }
    expect(gainBreakpoints(volume, clip, 45, 25)).toEqual([]);
    expect(gainBreakpoints(volume, clip, 45, Number.NaN)).toEqual([]);
  });

  it("clipGainDipsInWindow matches full clipGainDips inside window and compileEnvelope stays exact", () => {
    const volume: VolumePoint[] = Array.from({ length: 60 }, (_, i) => ({
      time: i * 5,
      value: 0.5 + (i % 5) * 0.1,
    }));
    const clip = clipRow({
      id: "c1",
      track_id: "t1",
      source_start: 0,
      source_end: 200,
      timeline_start: 0,
      timeline_end: 200,
      fade_in_ms: 40,
      fade_out_ms: 40,
      mute_regions: Array.from({ length: 30 }, (_, i) => ({
        start_s: i * 6 + 1,
        end_s: i * 6 + 2,
        gain_db: i % 2 === 0 ? null : -15,
      })),
      ignored_word_regions: Array.from({ length: 20 }, (_, i) => ({
        start_s: i * 9 + 3,
        end_s: i * 9 + 3.6,
        gain_db: null,
      })),
      off_speaker_mute_regions: Array.from({ length: 25 }, (_, i) => ({
        start_s: i * 7 + 4,
        end_s: i * 7 + 5,
      })),
    });

    const full = clipGainDips([clip], volume);
    const win = clipGainDipsInWindow([clip], volume, 30, 80);
    expect(win.length).toBeGreaterThan(0);
    for (const dip of win) {
      const match = full.find(
        (d) =>
          d.clipId === dip.clipId &&
          d.points[0]?.time === dip.points[0]?.time &&
          d.points.at(-1)?.time === dip.points.at(-1)?.time,
      );
      expect(match).toEqual(dip);
    }

    const fade = {
      timelineStartSec: 0,
      timelineEndSec: 200,
      sourceStartSec: 0,
      fadeInSec: 0.04,
      fadeOutSec: 0.04,
      mute: muteSpansOf(clip.mute_regions),
      automaticMute: [],
      gainLinear: 1,
    };
    const env = compileEnvelope(
      {
        ...fade,
        volume,
        fadeInCurve: "linear",
        fadeOutCurve: "linear",
        gainLinear: 1,
      },
      10,
      50,
      48000,
    );
    const expectedTimes = [10, ...gainBreakpoints(volume, fade, 10, 50), 50];
    expect(env.length).toBe(expectedTimes.length * 2);
    for (let i = 0; i < expectedTimes.length; i += 1) {
      expect(env[2 * i]).toBe(expectedTimes[i]! * 48000);
      expect(env[2 * i + 1]).toBe(
        effectiveGainAt(volume, fade, expectedTimes[i]!),
      );
    }
  });

  it("useScriptTurnModel preserves parity on spanning/non-monotonic turns and keeps untouched turn identity on currentMatch step", () => {
    const turns = [
      mkTurn("t0", "a", [0, 1, 2]),
      mkTurn("t1", "b", []), // empty / settling turn
      mkTurn("t2", "a", [3, 4, 5]),
      mkTurn("t3", "b", [6, 7, 8]),
    ];
    const matches: FindHit[] = [
      { indices: [2, 3] }, // spans t0 and t2
      { indices: [7] }, // in t3
      { indices: [8] }, // also in t3
    ];

    const { result, rerender } = renderHook(
      ({ cur }: { cur: number | undefined }) =>
        useScriptTurnModel({
          turns,
          showCutText: false,
          editing: null,
          playing: [1, 7],
          struck: [4],
          selection: null,
          carets: [{ before: 6 }],
          matches,
          currentMatch: cur,
          canSeekTurn: true,
          canSpeaker: true,
        }),
      { initialProps: { cur: 0 as number | undefined } },
    );

    expect(result.current.playingByTurn).toEqual([[1], [], [], [7]]);
    expect(result.current.struckByTurn).toEqual([[], [], [4], []]);
    expect(result.current.caretsByTurn).toEqual([[], [], [], [{ before: 6 }]]);
    expect(result.current.foundByTurn).toEqual([
      [{ indices: [2, 3], current: true }],
      [],
      [{ indices: [2, 3], current: true }],
      [
        { indices: [7], current: false },
        { indices: [8], current: false },
      ],
    ]);

    const t0AtZero = result.current.foundByTurn[0];
    const t1AtZero = result.current.foundByTurn[1];
    rerender({ cur: 1 });
    expect(result.current.foundByTurn[1]).toBe(t1AtZero);
    expect(result.current.foundByTurn[0]).not.toBe(t0AtZero);
    const t0AtOne = result.current.foundByTurn[0];
    const t2AtOne = result.current.foundByTurn[2];
    expect(result.current.foundByTurn).toEqual([
      [{ indices: [2, 3], current: false }],
      [],
      [{ indices: [2, 3], current: false }],
      [
        { indices: [7], current: true },
        { indices: [8], current: false },
      ],
    ]);

    // Stepping between matches in t3 must keep non-empty t0 and t2 array identity despite empty t1
    rerender({ cur: 2 });
    expect(result.current.foundByTurn[0]).toBe(t0AtOne);
    expect(result.current.foundByTurn[2]).toBe(t2AtOne);
    expect(result.current.foundByTurn[3]).toEqual([
      { indices: [7], current: false },
      { indices: [8], current: true },
    ]);

    rerender({ cur: 99 });
    expect(
      result.current.foundByTurn.every((list) =>
        list.every((hit) => !hit.current),
      ),
    ).toBe(true);

    // Non-monotonic turns fall back cleanly to slicePerRange parity
    const unordered = [mkTurn("u0", "a", [10, 11]), mkTurn("u1", "b", [0, 1])];
    const { result: unorderedRes } = renderHook(() =>
      useScriptTurnModel({
        turns: unordered,
        showCutText: false,
        editing: null,
        playing: [1, 10],
        struck: [11],
        selection: null,
        carets: [{ before: 0 }],
        matches: [{ indices: [1, 10] }],
        currentMatch: 0,
        canSeekTurn: true,
        canSpeaker: true,
      }),
    );
    expect(unorderedRes.current.playingByTurn).toEqual([[10], [1]]);
    expect(unorderedRes.current.foundByTurn).toEqual([
      [{ indices: [1, 10], current: true }],
      [{ indices: [1, 10], current: true }],
    ]);
  });

  it("keepPlanFor and keepPlanForSeams handle cascading blocker chains and shared records identically", () => {
    const mkRecord = (
      id: string,
      state: "ready" | "blocked" | "history_only",
      blocked_by: string[] = [],
    ): AppliedEditRecord => ({
      id,
      operation: "approve_edits",
      applied_at: "2027-01-01T00:00:00Z",
      track_ids: ["t1"],
      timeline_start: 1,
      timeline_end: 2,
      source_start: 1,
      source_end: 2,
      reason: "filler",
      params: {},
      restore:
        state === "blocked"
          ? { state, code: "blocked", message: state, blocked_by }
          : { state },
    });
    const left = clipRow({ id: "l", track_id: "t1" });
    const right = clipRow({ id: "r", track_id: "t1" });
    const mkSeam = (
      id: `eb:${string}:${string}`,
      records: AppliedEditRecord[],
    ): CutSeam => ({
      kind: "cut",
      id,
      trackId: "t1",
      left,
      right,
      joinSec: 5,
      abuts: true,
      removedSec: 0.5,
      records,
    });

    const seams: CutSeam[] = [
      mkSeam("eb:l:r0", [mkRecord("r0", "history_only")]),
      mkSeam("eb:l:r1", [mkRecord("r1", "blocked", ["r0"])]),
      mkSeam("eb:l:r2", [mkRecord("r2", "blocked", ["r1"])]),
      mkSeam("eb:l:r3", [mkRecord("r3", "ready")]),
      mkSeam("eb:l:r4", [mkRecord("r4", "blocked", ["r3", "r5"])]),
      mkSeam("eb:l:r5", [mkRecord("r5", "ready")]),
      mkSeam("eb:l:r6", [mkRecord("r6", "blocked", [])]),
    ];

    expect(keepPlanForSeams(seams, "host")).toEqual(
      referenceKeepPlanForSeams(seams, "host"),
    );
    expect(keepPlanFor(seams[3]!.records, "host")).toEqual({
      kind: "restore",
      ids: ["r3"],
      trackCount: 1,
    });
  });

  it("handles large 3-hour scale workloads cleanly without errors", () => {
    const mutes = Array.from({ length: 800 }, (_, i) => ({
      start_s: i * 12,
      end_s: i * 12 + 0.5,
      gain_db: i % 2 === 0 ? null : -18,
    }));
    const spans = muteSpansOf(mutes);
    expect(spans).toHaveLength(800);

    const volume: VolumePoint[] = Array.from({ length: 1500 }, (_, i) => ({
      time: i * 7,
      value: 0.8 + (i % 5) * 0.04,
    }));
    const env = compileEnvelope(
      {
        volume,
        timelineStartSec: 0,
        timelineEndSec: 10000,
        sourceStartSec: 0,
        mute: spans,
        automaticMute: [],
        fadeInSec: 0.02,
        fadeOutSec: 0.02,
        fadeInCurve: "linear",
        fadeOutCurve: "linear",
        gainLinear: 1,
      },
      0,
      10000,
      48000,
    );
    expect(env.length).toBeGreaterThan(3000);

    const tracks = [sampleTrack({ id: "t1" }), sampleTrack({ id: "t2" })];
    const clip = clipRow({
      id: "c0",
      track_id: "t1",
      source_start: 0,
      source_end: 10000,
      timeline_start: 0,
      timeline_end: 10000,
      mute_regions: mutes,
    });
    expect(
      clipGainDipsInWindow([clip], volume, 100, 300).length,
    ).toBeGreaterThan(0);

    const layout = buildProxyLayout(
      {
        manifest: {
          mode: "edited",
          revision: "r1",
          project_basis: {
            history_head_id: "h1",
            render_hashes: { t1: "a".repeat(64) },
            clips: {
              c0: {
                track_id: "t1",
                origin_track_id: "t1",
                source_id: null,
                source_start: 0,
                source_end: 10000,
                timeline_start: 0,
                timeline_end: 10000,
              },
            },
          },
          tracks: {
            t1: {
              hash: "a".repeat(64),
              chunk_sec: 10,
              overlap_ms: 20,
              chunk_count: 1000,
              duration_sec: 10000,
              urls: Array.from({ length: 1000 }, (_, i) => `/c/${i}`),
            },
          },
          artifacts: {},
          occurrences: {},
        },
        clipsByTrack: { t1: [clip] },
        volumeByTrack: { t1: volume },
        tracks: tracks.slice(0, 1).map((t) => ({
          id: t.id,
          gain_db: 0,
          muted: false,
        })),
        durationSec: 10000,
        playUntilSec: 10000,
      },
      48000,
      new SegmentIdInterner(),
    );
    expect(layout.layout.tracks[0]?.segments).toHaveLength(1000);
  });
});

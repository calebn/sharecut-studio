import { describe, expect, it } from "vitest";
import {
  type AppliedMuteTarget,
  appliedMutesOnTrack,
} from "../edit/appliedMute";
import { at, first } from "../test/at";
import { appliedEditRecord, clipRow } from "../test/fixtures";
import type {
  AppliedEditRecord,
  ClipRow,
  ExactRangeTarget,
} from "../types/project";
import { isMuteRecord } from "../utils/appliedRecords";
import { sourceSecInClipToTimeline } from "../utils/timebase";
import {
  APPLIED_EDGE_EPS_SEC,
  type AppliedTick,
  appliedEditTicks,
  appliedEditTitle,
  recordAnchors,
  sourcePairFor,
} from "./appliedEditTicks";

const TRACK = "mira-voice";

describe("appliedEditTicks", () => {
  it("projects manual room fill through the inserted clips, without matching reused source", () => {
    const record = appliedEditRecord({
      operation: "fill_with_room_tone",
      source_start: null,
      source_end: null,
      timeline_start: null,
      timeline_end: null,
      params: {
        clips: [
          { clip_id: "fill-a", track_id: TRACK },
          { clip_id: "fill-b", track_id: TRACK },
        ],
        pad_samples: [
          {
            track_id: TRACK,
            source_id: null,
            source_start: 5,
            source_end: 5.25,
          },
          {
            track_id: TRACK,
            source_id: null,
            source_start: 5,
            source_end: 5.25,
          },
        ],
      },
    });
    const clips = [
      clipRow({
        id: "original",
        source_start: 5,
        source_end: 5.25,
        timeline_start: 0,
        timeline_end: 0.25,
      }),
      clipRow({
        id: "fill-a",
        source_start: 5,
        source_end: 5.25,
        timeline_start: 2,
        timeline_end: 2.25,
      }),
      clipRow({
        id: "fill-b",
        source_start: 5,
        source_end: 5.25,
        timeline_start: 2.25,
        timeline_end: 2.5,
      }),
    ];
    expect(
      appliedEditTicks([record], TRACK, clips).map((tick) => tick.sec),
    ).toEqual([2, 2.25]);
    expect(
      appliedEditTicks([record], TRACK, [first(clips), at(clips, 2)]).map(
        (tick) => tick.sec,
      ),
    ).toEqual([2.25]);
  });
  it.each(["cut", "mute"])(
    "projects exact %s islands only at the selected repeated placement",
    (action) => {
      const original = clipRow({
        id: "selected-copy",
        track_id: TRACK,
        source_id: "recording",
        source_start: 0,
        source_end: 5,
        timeline_start: 10,
        timeline_end: 15,
      });
      const target: ExactRangeTarget = {
        kind: "exact_range",
        intervals: [
          { start: 11, end: 12 },
          { start: 13, end: 14 },
        ],
        track_ids: [TRACK],
        clips: [{ ...original, mute_regions: [] }],
        media_seals: { [TRACK]: "seal" },
      };
      const record = appliedEditRecord({
        operation: "edit_selected_range",
        source_start: null,
        source_end: null,
        timeline_start: 11,
        timeline_end: 14,
        params: { action, exact_range: target },
        reason: null,
      });
      const firstCopy = {
        ...original,
        id: "first-copy",
        timeline_start: 0,
        timeline_end: 5,
      };
      const kept =
        action === "mute"
          ? [original]
          : [
              { ...original, id: "left", source_end: 1, timeline_end: 11 },
              {
                ...original,
                id: "middle",
                source_start: 2,
                source_end: 3,
                timeline_start: 12,
                timeline_end: 13,
              },
              {
                ...original,
                id: "right",
                source_start: 4,
                timeline_start: 14,
                timeline_end: 15,
              },
            ];
      const ticks = appliedEditTicks([record], TRACK, [firstCopy, ...kept]);
      expect(ticks.map((t) => t.sec)).toEqual(
        action === "mute" ? [11, 12, 13, 14] : [],
      );
      expect(appliedEditTitle(record)).toBe(action === "mute" ? "Mute" : "Cut");
      expect(appliedEditTicks([record], "peer", [firstCopy])).toEqual([]);
    },
  );
  it("draws no tick for stacked ripples, only for the trim", () => {
    const clips = [
      clipRow({
        id: "c1",
        source_start: 0,
        source_end: 5,
        timeline_start: 0,
        timeline_end: 5,
      }),
      clipRow({
        id: "c2",
        source_start: 15,
        source_end: 40,
        timeline_start: 5,
        timeline_end: 30,
      }),
      clipRow({
        id: "c3",
        source_start: 50,
        source_end: 58,
        timeline_start: 30,
        timeline_end: 38,
      }),
    ];
    const rippleA = appliedEditRecord({
      id: "ripple-a",
      operation: "ripple_delete",
      timeline_start: 40,
      timeline_end: 50,
      source_start: null,
      source_end: null,
      params: { per_track_source: { [TRACK]: [40, 50] } },
    });
    const rippleB = appliedEditRecord({
      id: "ripple-b",
      operation: "ripple_delete",
      timeline_start: 5,
      timeline_end: 15,
      source_start: null,
      source_end: null,
      params: { per_track_source: { [TRACK]: [5, 15] } },
    });
    const trim = appliedEditRecord({
      id: "trim",
      operation: "trim_clip_edge",
      timeline_start: 30,
      timeline_end: 40,
      source_start: 50,
      source_end: 58,
      params: { edge: "out" },
    });

    const ticks = appliedEditTicks([rippleA, rippleB, trim], TRACK, clips);

    expect(ticks).toHaveLength(1);
    expect(ticks.map((t) => ({ recordId: t.recordId, sec: t.sec }))).toEqual([
      { recordId: "trim", sec: 38 },
    ]);
    for (const t of ticks) {
      expect(t.sec).toBeLessThanOrEqual(38);
      expect((t as { width?: number }).width).toBeUndefined();
    }
  });

  it("drops a legacy ripple_delete with no source clocks", () => {
    const clips = [
      clipRow({
        source_start: 0,
        source_end: 60,
        timeline_start: 0,
        timeline_end: 1160,
      }),
    ];
    const legacy = appliedEditRecord({
      id: "legacy",
      operation: "ripple_delete",
      timeline_start: 0,
      timeline_end: 1334.8,
      source_start: null,
      source_end: null,
      params: {},
    });
    expect(appliedEditTicks([legacy], TRACK, clips)).toEqual([]);
  });

  it("drops records on another track", () => {
    const clips = [clipRow()];
    const other = appliedEditRecord({ id: "other", track_ids: ["ari-voice"] });
    expect(appliedEditTicks([other], TRACK, clips)).toEqual([]);
  });

  it("maps split_clips_at through split_source_by_track to one edge tick", () => {
    const clips = [
      clipRow({
        id: "left",
        source_start: 0,
        source_end: 5,
        timeline_start: 0,
        timeline_end: 5,
      }),
      clipRow({
        id: "right",
        source_start: 5,
        source_end: 10,
        timeline_start: 5,
        timeline_end: 10,
      }),
    ];
    const split = appliedEditRecord({
      id: "split",
      operation: "split_clips_at",
      timeline_start: 5,
      timeline_end: 5,
      source_start: null,
      source_end: null,
      params: { split_source_by_track: { [TRACK]: 5 } },
    });
    const ticks = appliedEditTicks([split], TRACK, clips);
    expect(ticks).toHaveLength(1);
    expect(ticks[0]).toMatchObject({ sec: 5 });
  });

  it("gives nothing for approve_split without split_source_by_track, even with a decision source clock", () => {
    const clips = [
      clipRow({
        id: "left",
        source_start: 0,
        source_end: 5,
        timeline_start: 0,
        timeline_end: 5,
      }),
      clipRow({
        id: "right",
        source_start: 5,
        source_end: 10,
        timeline_start: 5,
        timeline_end: 10,
      }),
    ];
    const approveSplit = appliedEditRecord({
      id: "approve-split",
      operation: "approve_split",
      source_start: 5,
      source_end: 5,
      params: {},
    });
    expect(appliedEditTicks([approveSplit], TRACK, clips)).toEqual([]);
  });

  it("gives one edge tick for a roll_clip_join", () => {
    const clips = [
      clipRow({
        id: "left",
        source_start: 0,
        source_end: 6,
        timeline_start: 0,
        timeline_end: 20,
      }),
      clipRow({
        id: "right",
        source_start: 6,
        source_end: 12,
        timeline_start: 20,
        timeline_end: 26,
      }),
    ];
    const roll = appliedEditRecord({
      id: "roll",
      operation: "roll_clip_join",
      source_start: 6,
      source_end: 6,
    });
    const ticks = appliedEditTicks([roll], TRACK, clips);
    expect(ticks).toHaveLength(1);
    expect(ticks[0]).toMatchObject({ sec: 20 });
  });

  it("gives two edge ticks for a mute inside a clip", () => {
    const clips = [
      clipRow({
        id: "c",
        source_start: 0,
        source_end: 10,
        timeline_start: 20,
        timeline_end: 30,
      }),
    ];
    const mute = appliedEditRecord({
      id: "mute",
      operation: "approve_edits",
      source_start: 2,
      source_end: 3,
      params: { mute: true },
    });
    const ticks = appliedEditTicks([mute], TRACK, clips);
    expect(ticks.map((t) => t.sec)).toEqual([22, 23]);
    expect(ticks.every((t) => t.mute)).toBe(true);
  });

  it("flags only a mute record's ticks as mute", () => {
    const clips = [
      clipRow({
        id: "c",
        source_start: 0,
        source_end: 10,
        timeline_start: 20,
        timeline_end: 30,
      }),
    ];
    const roll = appliedEditRecord({
      id: "roll",
      operation: "roll_clip_join",
      params: { clips: [{ clip_id: "c", track_id: TRACK }] },
    });
    expect(appliedEditTicks([roll], TRACK, clips).some((t) => t.mute)).toBe(
      false,
    );
  });

  it("gives a tick at the moved clip's timeline_start for move_clips", () => {
    const clips = [
      clipRow({
        id: "moved",
        source_start: 0,
        source_end: 5,
        timeline_start: 12,
        timeline_end: 17,
      }),
    ];
    const move = appliedEditRecord({
      id: "move",
      operation: "move_clips",
      params: { clips: [{ clip_id: "moved", track_id: TRACK }] },
    });
    const ticks = appliedEditTicks([move], TRACK, clips);
    expect(ticks).toHaveLength(1);
    expect(ticks[0]).toMatchObject({ sec: 12 });
  });

  it("drops a removal whose anchor edge was later trimmed away", () => {
    const clips = [
      clipRow({
        id: "c",
        source_start: 20,
        source_end: 30,
        timeline_start: 0,
        timeline_end: 10,
      }),
    ];
    const ripple = appliedEditRecord({
      id: "ripple",
      operation: "ripple_delete",
      source_start: null,
      source_end: null,
      params: { per_track_source: { [TRACK]: [2, 3] } },
    });
    expect(appliedEditTicks([ripple], TRACK, clips)).toEqual([]);
  });

  it("breaks a single-edge tie by the record's stored timeline clock", () => {
    const clips = [
      clipRow({
        id: "first",
        source_start: 0,
        source_end: 6,
        timeline_start: 0,
        timeline_end: 6,
      }),
      clipRow({
        id: "copy",
        source_start: 0,
        source_end: 6,
        timeline_start: 20,
        timeline_end: 26,
      }),
    ];
    const trim = appliedEditRecord({
      id: "trim",
      operation: "trim_clip_edge",
      timeline_start: 20,
      timeline_end: 26,
      source_start: 0,
      source_end: 6,
      params: { edge: "out" },
    });
    const ticks = appliedEditTicks([trim], TRACK, clips);
    expect(ticks.map((t) => t.sec)).toEqual([26]);
  });

  it("matches naive linear-scan order when ties exist on shuffled clips", () => {
    const clips: ClipRow[] = [
      clipRow({
        id: "second-in-src-but-first-in-lane",
        source_start: 10,
        source_end: 15,
        timeline_start: 5,
        timeline_end: 10,
      }),
      clipRow({
        id: "dup-edge",
        source_start: 10,
        source_end: 15,
        timeline_start: 5,
        timeline_end: 10,
      }),
      clipRow({
        id: "first-in-src-later-in-lane",
        source_start: 0,
        source_end: 5,
        timeline_start: 20,
        timeline_end: 25,
      }),
    ];
    const records: AppliedEditRecord[] = [
      appliedEditRecord({
        id: "mute-tied",
        operation: "approve_edits",
        track_ids: [TRACK],
        timeline_start: null,
        timeline_end: null,
        source_start: 12,
        source_end: 13,
        params: { mute: true },
      }),
      appliedEditRecord({
        id: "trim-tied",
        operation: "trim_clip_edge",
        track_ids: [TRACK],
        timeline_start: 5,
        timeline_end: 10,
        source_start: 10,
        source_end: 15,
        params: { edge: "in" },
      }),
      appliedEditRecord({
        id: "move-by-id",
        operation: "move_clips",
        track_ids: [TRACK],
        params: {
          clips: [{ clip_id: "first-in-src-later-in-lane", track_id: TRACK }],
        },
      }),
    ];
    expect(appliedEditTicks(records, TRACK, clips)).toEqual([
      { key: "mute-tied:0", recordId: "mute-tied", mute: true, sec: 7 },
      { key: "mute-tied:1", recordId: "mute-tied", mute: true, sec: 8 },
      { key: "trim-tied:0", recordId: "trim-tied", mute: false, sec: 5 },
      { key: "move-by-id:0", recordId: "move-by-id", mute: false, sec: 20 },
    ]);
  });

  it("matches naive results and speeds up appliedEditTicks + appliedMutesOnTrack >= 10x on 1,500 clips and 1,000 records", () => {
    const clipCount = 1500;
    const recordCount = 1000;
    const clips: ClipRow[] = Array.from({ length: clipCount }, (_, i) =>
      clipRow({
        id: `c-${i}`,
        track_id: TRACK,
        source_id: "src-a",
        source_start: i * 6,
        source_end: i * 6 + 4.5,
        timeline_start: i * 4.5,
        timeline_end: (i + 1) * 4.5,
      }),
    );

    const records: AppliedEditRecord[] = Array.from(
      { length: recordCount },
      (_, i) => {
        const clipIdx = (i * 7) % clipCount;
        const srcBase = clipIdx * 6;
        const tlBase = clipIdx * 4.5;
        if (i % 4 === 0) {
          return appliedEditRecord({
            id: `restorable-mute-${i}`,
            operation: "approve_edits",
            track_ids: [TRACK],
            timeline_start: tlBase + 1,
            timeline_end: tlBase + 2.2,
            source_start: srcBase + 1,
            source_end: srcBase + 2.2,
            params: { mute: true },
            restore: { state: "ready" },
          });
        }
        if (i % 4 === 1) {
          return appliedEditRecord({
            id: `edge-mute-${i}`,
            operation: "approve_edits",
            track_ids: [TRACK],
            timeline_start: tlBase + 0.5,
            timeline_end: tlBase + 1.5,
            source_start: srcBase + 0.5,
            source_end: srcBase + 1.5,
            params: { mute: true },
          });
        }
        if (i % 4 === 2) {
          return appliedEditRecord({
            id: `trim-${i}`,
            operation: "trim_clip_edge",
            track_ids: [TRACK],
            timeline_start: tlBase,
            timeline_end: tlBase + 4.5,
            source_start: srcBase,
            source_end: srcBase + 4.5,
            params: { edge: i % 8 === 2 ? "in" : "out" },
          });
        }
        return appliedEditRecord({
          id: `move-${i}`,
          operation: "move_clips",
          track_ids: [TRACK],
          params: { clips: [{ clip_id: `c-${clipIdx}`, track_id: TRACK }] },
        });
      },
    );

    function naiveScan(
      recs: readonly AppliedEditRecord[],
      lane: readonly ClipRow[],
    ) {
      const tickRecords = recs.filter((r) => r.restore?.state !== "ready");
      const ticksOut: AppliedTick[] = [];
      for (const record of tickRecords) {
        if (!record.track_ids.includes(TRACK)) continue;
        const { kind, anchors, clipIds, timelineSecs } = recordAnchors(
          record,
          TRACK,
        );
        if (kind !== "edge") continue;
        const secs: number[] = timelineSecs ? [...timelineSecs] : [];
        if (!timelineSecs) {
          for (const anchor of anchors) {
            let best: number | null = null;
            for (const c of lane) {
              let cand: number | null = null;
              if (
                anchor.side === "end" &&
                Math.abs(c.source_end - anchor.sourceSec) <=
                  APPLIED_EDGE_EPS_SEC
              ) {
                cand = c.timeline_end;
              } else if (
                anchor.side === "start" &&
                Math.abs(c.source_start - anchor.sourceSec) <=
                  APPLIED_EDGE_EPS_SEC
              ) {
                cand = c.timeline_start;
              } else if (anchor.side === "inside") {
                cand = sourceSecInClipToTimeline(c, anchor.sourceSec);
              }
              if (cand == null) continue;
              if (
                best == null ||
                (anchor.nearSec != null &&
                  Math.abs(cand - anchor.nearSec) <
                    Math.abs(best - anchor.nearSec))
              ) {
                best = cand;
              }
            }
            if (best != null) secs.push(best);
          }
          for (const id of clipIds ?? []) {
            const c = lane.find((row) => row.id === id);
            if (c) secs.push(c.timeline_start);
          }
        }
        const mute = isMuteRecord(record);
        const deduped: number[] = [];
        for (const sec of secs) {
          if (!deduped.some((s) => Math.abs(s - sec) <= APPLIED_EDGE_EPS_SEC)) {
            deduped.push(sec);
          }
        }
        deduped.forEach((sec, idx) => {
          ticksOut.push({
            key: `${record.id}:${idx}`,
            recordId: record.id,
            mute,
            sec,
          });
        });
      }

      const mutesOut: AppliedMuteTarget[] = [];
      for (const record of recs) {
        if (
          !record.track_ids.includes(TRACK) ||
          !isMuteRecord(record) ||
          record.restore?.state !== "ready"
        ) {
          continue;
        }
        const pair = sourcePairFor(record, TRACK);
        if (!pair || pair[1] <= pair[0]) continue;
        let best: {
          tlA: number;
          tlB: number;
          srcA: number;
          srcB: number;
        } | null = null;
        for (const clip of lane) {
          const loSrc = Math.max(clip.source_start, pair[0]);
          const hiSrc = Math.min(clip.source_end, pair[1]);
          if (hiSrc - loSrc <= APPLIED_EDGE_EPS_SEC) continue;
          const tlA = sourceSecInClipToTimeline(clip, loSrc);
          const tlB = sourceSecInClipToTimeline(clip, hiSrc);
          if (tlA == null || tlB == null || tlB <= tlA) continue;
          if (
            best == null ||
            (record.timeline_start != null &&
              Math.abs(tlA - record.timeline_start) <
                Math.abs(best.tlA - record.timeline_start))
          ) {
            best = { tlA, tlB, srcA: loSrc, srcB: hiSrc };
          }
        }
        if (best) {
          mutesOut.push({
            record,
            trackId: TRACK,
            timelineStart: best.tlA,
            timelineEnd: best.tlB,
            sourceStart: best.srcA,
            sourceEnd: best.srcB,
          });
        }
      }
      return { ticksOut, mutesOut };
    }

    const expected = naiveScan(records, clips);
    const tickRecords = records.filter((r) => r.restore?.state !== "ready");
    expect(appliedEditTicks(tickRecords, TRACK, clips)).toEqual(
      expected.ticksOut,
    );
    expect(appliedMutesOnTrack(records, TRACK, clips)).toEqual(
      expected.mutesOut,
    );

    const naiveStart = performance.now();
    for (let run = 0; run < 3; run += 1) {
      naiveScan(records, clips);
    }
    const naiveMs = performance.now() - naiveStart;

    const indexedStart = performance.now();
    for (let run = 0; run < 3; run += 1) {
      appliedEditTicks(tickRecords, TRACK, clips);
      appliedMutesOnTrack(records, TRACK, clips);
    }
    const indexedMs = Math.max(0.01, performance.now() - indexedStart);

    expect(naiveMs / indexedMs).toBeGreaterThanOrEqual(10);
  });

  it("draws nothing for delete_clips, which records no source clocks", () => {
    const clips = [clipRow({ source_start: 2, source_end: 3 })];
    const del = appliedEditRecord({
      id: "del",
      operation: "delete_clips",
      params: { clip_ids: ["gone"], ripple: false },
    });
    expect(appliedEditTicks([del], TRACK, clips)).toEqual([]);
  });

  it.each(["balance_levels", "extract_room_tone_beds", "fill_gate_holes"])(
    "draws no point tick for track-wide %s",
    (operation) => {
      const clips = [clipRow({ source_start: 0, source_end: 10 })];
      const rec = appliedEditRecord({
        id: operation,
        operation,
        track_ids: [TRACK],
        source_start: null,
        source_end: null,
        timeline_start: null,
        timeline_end: null,
      });
      expect(appliedEditTicks([rec], TRACK, clips)).toEqual([]);
    },
  );
});

describe("appliedEditTitle", () => {
  it("labels a ripple delete with no reason", () => {
    expect(
      appliedEditTitle(
        appliedEditRecord({ operation: "ripple_delete", reason: null }),
      ),
    ).toBe("Ripple delete");
  });

  it("labels a decision-approved cut with its reason", () => {
    expect(
      appliedEditTitle(
        appliedEditRecord({ operation: "approve_edits", reason: "filler:um" }),
      ),
    ).toBe('Cut: Filler word "um"');
  });

  it("drops a host or agent source code from the title", () => {
    for (const reason of ["host:range", "agent:range", "pipeline:x"]) {
      expect(
        appliedEditTitle(
          appliedEditRecord({ operation: "approve_edits", reason }),
        ),
      ).toBe("Cut");
    }
  });

  it("labels a mute record regardless of operation", () => {
    expect(
      appliedEditTitle(
        appliedEditRecord({
          operation: "approve_edits",
          reason: null,
          params: { mute: true },
        }),
      ),
    ).toBe("Mute");
  });

  it("labels pipeline auto-edit operations in plain English", () => {
    expect(
      appliedEditTitle(
        appliedEditRecord({
          operation: "balance_levels",
          reason: "target -20 LUFS",
        }),
      ),
    ).toBe("Auto levels: target -20 LUFS");
    expect(
      appliedEditTitle(
        appliedEditRecord({
          operation: "extract_room_tone_beds",
          reason: null,
        }),
      ),
    ).toBe("Room-tone bed");
    expect(
      appliedEditTitle(
        appliedEditRecord({
          operation: "fill_gate_holes",
          reason: "mode auto",
        }),
      ),
    ).toBe("Gate fill: mode auto");
  });

  it("humanizes an unknown operation as a fallback", () => {
    expect(
      appliedEditTitle(appliedEditRecord({ operation: "remove", reason: "x" })),
    ).toBe("Remove: x");
  });
});

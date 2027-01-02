import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { seamsOnTrack } from "../edit/seam";
import { planDecision } from "../review/advance";
import type { ReviewEntry } from "../review/reviewItems";
import {
  mergeOpen,
  type ReviewSession,
  reviewSession,
  useReviewSession,
} from "../review/reviewSession";
import {
  appliedEditRecord,
  clipRow,
  minimalProject,
  sampleTrack,
} from "../test/fixtures";
import { selectionAllIgnored } from "../transcript/ignoredWords";
import { RIPPLE_EDGE_EPS_SEC, TIME_EPS_SEC } from "../types/limits.generated";
import type {
  AppliedEditRecord,
  AutomationPoint,
  EditBoundaryView,
  TranscriptWordView,
} from "../types/project";
import { envelopeValueAt } from "../utils/envelopes";
import { rippleTrackIds } from "../utils/rippleScope";
import { mergeTicks } from "./snapOverlay";

function referenceEnvelopeValueAt(
  points: readonly AutomationPoint[],
  time: number,
): number {
  if (points.length === 0) return 1;
  const sorted = [...points].sort((a, b) => a.time - b.time);
  if (time < sorted[0]!.time) return sorted[0]!.value;
  for (let i = 1; i < sorted.length; i++) {
    const next = sorted[i]!;
    if (time < next.time) {
      const previous = sorted[i - 1]!;
      return (
        previous.value +
        ((next.value - previous.value) * (time - previous.time)) /
          (next.time - previous.time)
      );
    }
  }
  return sorted[sorted.length - 1]!.value;
}

describe("Round 14 FE perf & parity", () => {
  it("selectionAllIgnored matches single-word scan across duplicates, sources, and 30k words", () => {
    const makeWord = (
      word_index: number,
      ignored: boolean,
    ): TranscriptWordView => ({
      text: `w${word_index}`,
      start: word_index * 0.2,
      end: word_index * 0.2 + 0.15,
      word_index,
      ignored,
    });

    // Duplicate word_index across utterances: first matching word wins just like findTranscriptWordIn
    const dupProject = minimalProject({
      transcript: {
        utterances: [
          {
            speaker: "Host",
            text: "w0 w1",
            track_id: "t1",
            source_id: null,
            start: 0,
            end: 2,
            words: [makeWord(0, true), makeWord(1, true)],
          },
          {
            speaker: "Host",
            text: "w1",
            track_id: "t1",
            source_id: null,
            start: 2,
            end: 3,
            words: [makeWord(1, false)],
          },
          {
            speaker: "Host",
            text: "w0",
            track_id: "t1",
            source_id: "src-alt",
            start: 0,
            end: 2,
            words: [makeWord(0, false)],
          },
        ],
      },
    });
    expect(selectionAllIgnored(dupProject, "t1", 0, 1, null)).toBe(true);
    expect(selectionAllIgnored(dupProject, "t1", 1, 0, null)).toBe(true);
    expect(selectionAllIgnored(dupProject, "t1", 0, 1, "src-alt")).toBe(false);
    expect(selectionAllIgnored(dupProject, "t1", 50, 60, null)).toBe(false);
    expect(selectionAllIgnored(null, "t1", 0, 5)).toBe(false);

    // 30,000 words across 300 utterances, selecting 1,500 ignored words near end
    const utterances = Array.from({ length: 300 }, (_, u) => ({
      speaker: "Host",
      text: "w",
      track_id: "t1",
      source_id: null,
      start: u * 20,
      end: (u + 1) * 20,
      words: Array.from({ length: 100 }, (_, w) => makeWord(u * 100 + w, true)),
    }));
    const largeProject = minimalProject({
      transcript: { utterances },
    });
    expect(selectionAllIgnored(largeProject, "t1", 28000, 29499, null)).toBe(
      true,
    );
    utterances[290]!.words[50]!.ignored = false;
    expect(selectionAllIgnored(largeProject, "t1", 28000, 29499, null)).toBe(
      false,
    );
  });

  it("envelopeValueAt matches reference across unsorted, duplicate, boundary, NaN, and 1500-point automation", () => {
    expect(envelopeValueAt([], 4.2)).toBe(1);

    const messy: AutomationPoint[] = [
      { id: "p3", time: 5, value: 0.2 },
      { id: "p0", time: 0, value: 1.0 },
      { id: "p2a", time: 2, value: 0.4 },
      { id: "p2b", time: 2, value: 0.9 },
      { id: "p1", time: 1, value: 0.6 },
    ];
    for (const t of [-1, 0, 0.5, 1, 1.5, 2, 3.5, 5, 10, Number.NaN]) {
      const got = envelopeValueAt(messy, t);
      const want = referenceEnvelopeValueAt(messy, t);
      if (Number.isNaN(want)) {
        expect(Number.isNaN(got)).toBe(true);
      } else {
        expect(got).toBe(want);
      }
    }

    const withNaN: AutomationPoint[] = [
      { id: "a", time: 0, value: 1 },
      { id: "b", time: Number.NaN, value: 0.5 },
      { id: "c", time: 4, value: 0.8 },
    ];
    expect(envelopeValueAt(withNaN, 2)).toBe(
      referenceEnvelopeValueAt(withNaN, 2),
    );

    const large: AutomationPoint[] = Array.from({ length: 1500 }, (_, i) => ({
      id: `pt-${i}`,
      time: i * 0.5,
      value: 0.2 + ((i % 7) / 7) * 0.8,
    }));
    for (let k = 0; k < 240; k++) {
      const t = k * 3.11;
      expect(envelopeValueAt(large, t)).toBe(
        referenceEnvelopeValueAt(large, t),
      );
    }
  });

  it("mergeTicks and rippleTrackIds preserve exact eps boundaries and scale cleanly", () => {
    const base = [10, 2, 6, 4];
    const extra = [
      2 + TIME_EPS_SEC * 0.5,
      6.5,
      6.5 + TIME_EPS_SEC * 0.1,
      Number.NaN,
    ];
    const expectedNaNless = mergeTicks(
      [2, 4, 6, 10],
      [2 + TIME_EPS_SEC * 0.5, 6.5],
      TIME_EPS_SEC,
    );
    expect(expectedNaNless).toEqual([2, 4, 6, 6.5, 10]);
    const withNaN = mergeTicks(base, extra, TIME_EPS_SEC);
    expect(withNaN.filter((v) => !Number.isNaN(v))).toEqual([
      2,
      4,
      6,
      6.5,
      6.5 + TIME_EPS_SEC * 0.1,
      10,
    ]);
    expect(withNaN.some(Number.isNaN)).toBe(true);

    // IEEE-754 sec - eps rounding counterexample: base contains both (sec - eps) and sec
    expect(
      mergeTicks(
        [0.299999999, 0.30000000000000004],
        [0.30000000000000004],
        TIME_EPS_SEC,
      ),
    ).toEqual([0.299999999, 0.30000000000000004]);

    const largeTicks = Array.from({ length: 1000 }, (_, i) => i * 2);
    const largeExtra = Array.from({ length: 1000 }, (_, i) => i * 2 + 1);
    const merged = mergeTicks(largeTicks, largeExtra, TIME_EPS_SEC);
    expect(merged).toHaveLength(2000);
    expect(merged[0]).toBe(0);
    expect(merged[1999]).toBe(1999);

    const project = {
      tracks: [
        sampleTrack({ id: "talk-1", role: "dialogue" }),
        sampleTrack({ id: "talk-2", role: "dialogue" }),
        sampleTrack({ id: "seg-clear", role: "music" }),
        sampleTrack({ id: "seg-touch-hi", role: "music" }),
        sampleTrack({ id: "seg-overlap", role: "sfx" }),
        sampleTrack({ id: "empty-extra", role: "music" }),
      ],
      clips: {
        tracks: {
          "talk-1": Array.from({ length: 500 }, (_, i) => ({
            source_id: "src-1",
            timeline_start: 10 + i * 2,
            timeline_end: 11 + i * 2,
          })),
          "talk-2": [
            { source_id: "src-2", timeline_start: 20, timeline_end: 25 },
          ],
          "seg-clear": [
            { source_id: "seg_intro", timeline_start: 0, timeline_end: 10 },
          ],
          // talk-1 ends at 11 -> said.start === clip.timeline_end - eps is NOT overlapping
          "seg-touch-hi": [
            {
              source_id: "seg_edge",
              timeline_start: 0,
              timeline_end: 10 + RIPPLE_EDGE_EPS_SEC,
            },
          ],
          "seg-overlap": [
            {
              source_id: "seg_bad",
              timeline_start: 0,
              timeline_end: 10.5,
            },
          ],
          "empty-extra": [],
        },
      },
    };
    expect(
      rippleTrackIds(project, ["empty-extra", "talk-1", "missing"]),
    ).toEqual(["talk-1", "talk-2", "seg-clear", "seg-touch-hi", "empty-extra"]);
  });

  it("seamsOnTrack assignRecords preserves latest tie-breaker and scales on timeline-only records", () => {
    // Timeline-only removal record equidistant between two drafts: later draft wins (`gap <= bestGap`)
    const c0 = clipRow({
      id: "c0",
      track_id: "t1",
      timeline_start: 0,
      timeline_end: 10 - 0.0078125,
      source_start: 0,
      source_end: 10 - 0.0078125,
    });
    const c1 = clipRow({
      id: "c1",
      track_id: "t1",
      timeline_start: 10 - 0.0078125,
      timeline_end: 10 + 0.0078125,
      source_start: 20,
      source_end: 20.015625,
    });
    const c2 = clipRow({
      id: "c2",
      track_id: "t1",
      timeline_start: 10 + 0.0078125,
      timeline_end: 15,
      source_start: 30,
      source_end: 34.9921875,
    });
    const tieRecord = appliedEditRecord({
      id: "rec-tie",
      operation: "ripple_delete",
      reason: "filler",
      track_ids: ["t1"],
      timeline_start: 10.0,
      timeline_end: 10.0,
      source_start: null,
      source_end: null,
    });
    const tieBoundaries: EditBoundaryView[] = [
      {
        id: "eb:c0:c1",
        track_id: "t1",
        left_clip_id: "c0",
        right_clip_id: "c1",
        timeline_join_sec: 10 - 0.0078125,
        has_cutaway: false,
        cutaway_source_start: 0,
        cutaway_source_end: 0,
        cutaway_word_ids: [],
      },
      {
        id: "eb:c1:c2",
        track_id: "t1",
        left_clip_id: "c1",
        right_clip_id: "c2",
        timeline_join_sec: 10 + 0.0078125,
        has_cutaway: false,
        cutaway_source_start: 0,
        cutaway_source_end: 0,
        cutaway_word_ids: [],
      },
    ];
    const tieProject = minimalProject({
      tracks: [sampleTrack({ id: "t1" })],
      clips: { tracks: { t1: [c0, c1, c2] }, clip_count: 3 },
      edit_boundaries: tieBoundaries,
      applied_edits: { count: 1, records: [tieRecord] },
    });
    const tieSeams = seamsOnTrack(tieProject, "t1");
    expect(tieSeams[0]!.kind === "cut" ? tieSeams[0]!.records : []).toEqual([]);
    expect(tieSeams[1]!.kind === "cut" ? tieSeams[1]!.records : []).toEqual([
      tieRecord,
    ]);

    // 120 seams x 480 timeline-only removal records
    const clips = Array.from({ length: 121 }, (_, i) =>
      clipRow({
        id: `k${i}`,
        track_id: "t1",
        timeline_start: i * 10,
        timeline_end: i * 10 + 10,
        source_start: i * 15,
        source_end: i * 15 + 10,
      }),
    );
    const records: AppliedEditRecord[] = Array.from({ length: 480 }, (_, i) =>
      appliedEditRecord({
        id: `r-${i}`,
        operation: "ripple_delete",
        reason: "filler",
        track_ids: ["t1"],
        timeline_start: ((i % 120) + 1) * 10,
        timeline_end: ((i % 120) + 1) * 10,
        source_start: null,
        source_end: null,
      }),
    );
    const largeBoundaries: EditBoundaryView[] = Array.from(
      { length: 120 },
      (_, i) => ({
        id: `eb:k${i}:k${i + 1}`,
        track_id: "t1",
        left_clip_id: `k${i}`,
        right_clip_id: `k${i + 1}`,
        timeline_join_sec: (i + 1) * 10,
        has_cutaway: true,
        cutaway_source_start: i * 15 + 10,
        cutaway_source_end: (i + 1) * 15,
        cutaway_word_ids: [],
      }),
    );
    const largeSeams = seamsOnTrack(
      minimalProject({
        tracks: [sampleTrack({ id: "t1" })],
        clips: { tracks: { t1: clips }, clip_count: clips.length },
        edit_boundaries: largeBoundaries,
        applied_edits: { count: records.length, records },
      }),
      "t1",
    );
    expect(largeSeams).toHaveLength(120);
    expect(
      largeSeams.reduce(
        (sum, s) => sum + (s.kind === "cut" ? s.records.length : 0),
        0,
      ),
    ).toBe(480);
  });

  it("reviewSession bulk decided, observe, and useReviewSession.decide preserve parity at 1000 items", () => {
    const entries: ReviewEntry[] = Array.from({ length: 1000 }, (_, i) => ({
      item: {
        id: `item-${i}`,
        kind: "filler",
        at: i,
        savedSeconds: 0.4,
      },
      content: {
        row: { snippet: `row-${i}`, time: "" },
        card: { title: `row-${i}`, time: "" },
      },
    }));
    const batchIds = entries.slice(0, 500).map((e) => e.item.id);
    const baseSession: ReviewSession = {
      decided: new Map(),
      selectedId: "item-0",
      filter: "all",
      speaker: null,
      sort: "kind",
      looksRight: new Set(["item-10", "item-505"]),
      words: new Map(),
      chosen: true,
    };
    const merged = mergeOpen(entries, baseSession.decided);
    const plan = planDecision(
      merged.map((e) => e.item),
      [...batchIds, "item-0", "item-1"],
      "applied",
    );
    const afterDecide = reviewSession(baseSession, {
      type: "decided",
      plan,
      snapshot: merged,
    });
    expect(afterDecide.decided.size).toBe(500);
    expect(afterDecide.selectedId).toBe("item-500");

    // Observe when item-10 left and returns open again
    const withoutBatch = reviewSession(afterDecide, {
      type: "observed",
      open: entries.slice(500),
    });
    expect(withoutBatch.decided.get("item-10")?.left).toBe(true);
    const restored = reviewSession(withoutBatch, {
      type: "observed",
      open: [entries[10]!, ...entries.slice(500)],
    });
    expect(restored.decided.has("item-10")).toBe(false);
    expect(restored.looksRight.has("item-10")).toBe(false);
    expect(restored.looksRight.has("item-505")).toBe(true);

    const { result } = renderHook(() => useReviewSession(entries));
    act(() => {
      const p = result.current.decide({ ids: batchIds, result: "applied" });
      expect(p?.decidedIds).toHaveLength(500);
    });
    expect(result.current.props.selectedId).toBe("item-500");
  });
});

import { act, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { HistoryPanel } from "../../../panels/HistoryPanel";
import { transcriptWordPresenceAnchor } from "../../../presence/anchors";
import { findMatches } from "../../../stages/edit/findMatches";
import { useDawStore } from "../../../state/dawStore";
import { clipRow, minimalProject, sampleTrack } from "../../../test/fixtures";
import type {
  CombinedUtterance,
  EditBoundaryView,
  HistoryEntryId,
  PendingEditView,
} from "../../../types/project";
import { historyStepContext } from "../../../utils/historyStepLabel";
import {
  buildScriptBase,
  scriptReviewSelectionOf,
  wordsTargetOf,
} from "./scriptModel";
import * as scriptModelIndexModule from "./scriptModelIndex";
import { withTrackMute } from "./scriptTrackMute";
import { applyWaitingMarks } from "./useScriptModel";
import { playIndexOf } from "./useScriptPlayback";

function makeTranscript(turnCount: number, wordsPerTurn = 6) {
  const tracks = [
    sampleTrack({ id: "t0", label: "Host", speaker: "Host" }),
    sampleTrack({ id: "t1", label: "Guest", speaker: "Guest" }),
  ];
  const utterances: CombinedUtterance[] = [];
  const nextWordIdx = [0, 0];
  let sec = 0;
  for (let t = 0; t < turnCount; t += 1) {
    const tr = t % 2;
    const words = Array.from({ length: wordsPerTurn }, (_, w) => ({
      text: w % 3 === 0 ? "um" : w % 2 === 0 ? "Studio" : "podcast",
      start: sec + w * 0.25,
      end: sec + w * 0.25 + 0.2,
      timeline_start: sec + w * 0.25,
      timeline_end: sec + w * 0.25 + 0.2,
      word_index: nextWordIdx[tr]!++,
      confidence: w === 1 ? 0.5 : 0.98,
    }));
    sec += wordsPerTurn * 0.3;
    utterances.push({
      id: `u${t}`,
      track_id: tracks[tr]!.id,
      source_id: `src${tr}`,
      speaker: tracks[tr]!.speaker,
      text: words.map((w) => w.text).join(" "),
      start: words[0]!.start,
      end: words[words.length - 1]!.end,
      timeline_start: words[0]!.timeline_start,
      timeline_end: words[words.length - 1]!.timeline_end,
      words,
    } as CombinedUtterance);
  }
  return { tracks, utterances };
}

describe("Round 11 script & history perf guarantees", () => {
  it("inherits PlayIndex across mute and waiting transforms without rebuilding, and caches per-turn timeOf lookups", () => {
    const { tracks, utterances } = makeTranscript(40);
    const pending: PendingEditView[] = [
      {
        id: "pe-1",
        type: "filler",
        track_id: "t0",
        track_ids: ["t0"],
        source_start: 0,
        source_end: 0.25,
        timeline_start: 0,
        timeline_end: 0.25,
        applied: false,
        label: "um",
      } as PendingEditView,
    ];
    const base = buildScriptBase({
      utterances,
      boundaries: [],
      person: (id, sp) => ({ name: sp || id, colorIndex: 0 }),
    });
    const host = {
      model: base,
      texts: [],
      silent: new Set<number>(),
      unsure: [],
      cutAway: new Set<string>(),
      hasWords: true,
    };

    const timeSpy = vi.spyOn(host.model, "timeOf");
    const pi1 = playIndexOf(host.model, host.silent);
    expect(timeSpy).toHaveBeenCalledTimes(40 * 6);

    const muted = withTrackMute(host, tracks[0]!.id);
    timeSpy.mockClear();
    const piMuted = playIndexOf(muted.model, muted.silent);
    expect(piMuted).toBe(pi1);
    expect(timeSpy).not.toHaveBeenCalled();

    const waited = applyWaitingMarks(
      host,
      new Map([["t0:src0:0", { verb: "cut" as const, suggestion: false }]]),
    );
    const piWaited = playIndexOf(waited.model, waited.silent);
    expect(piWaited).toBe(pi1);
    expect(timeSpy).not.toHaveBeenCalled();

    // Mutating only 1 turn's suggestion mark only queries timeOf for that turn.
    const suggestedModel = {
      ...host.model,
      turns: host.model.turns.map((turn, idx) =>
        idx === 0
          ? {
              ...turn,
              words: turn.words.map((w, wi) =>
                wi === 0
                  ? {
                      ...w,
                      mark: { kind: "suggested" as const, id: pending[0]!.id },
                    }
                  : w,
              ),
            }
          : turn,
      ),
    };
    timeSpy.mockClear();
    const piSuggested = playIndexOf(suggestedModel, host.silent);
    expect(piSuggested.entries.length).toBe(pi1.entries.length);
    expect(timeSpy).toHaveBeenCalledTimes(6);
    timeSpy.mockRestore();
  });

  it("reuses findMatches index across mute/waiting and keeps query cache isolated against mutation and case sensitivity", () => {
    const { utterances } = makeTranscript(20);
    const base = buildScriptBase({
      utterances,
      boundaries: [],
      person: (id, sp) => ({ name: sp || id, colorIndex: 0 }),
    });
    const host = {
      model: base,
      texts: [],
      silent: new Set<number>(),
      unsure: [],
      cutAway: new Set<string>(),
      hasWords: true,
    };

    const hits = findMatches(host.model.turns, "Studio", true);
    expect(hits.length).toBeGreaterThan(0);
    const initialCount = hits.length;
    // Mutating caller copy must not corrupt cached hits.
    hits.pop();
    const hitsAgain = findMatches(host.model.turns, "Studio", true);
    expect(hitsAgain.length).toBe(initialCount);

    // Case-insensitive search on same turns does not hit case-sensitive cache.
    const ciHits = findMatches(host.model.turns, "studio", false);
    expect(ciHits.length).toBe(initialCount);

    // Mute and waiting mark transforms share find output cleanly.
    const muted = withTrackMute(host, "t0");
    const waited = applyWaitingMarks(
      host,
      new Map([["t0:src0:0", { verb: "mute" as const, suggestion: false }]]),
    );
    expect(findMatches(muted.model.turns, "Studio", true)).toEqual(hitsAgain);
    expect(findMatches(waited.model.turns, "Studio", true)).toEqual(hitsAgain);
  });

  it("fast-paths direct waiting marks without building full word-slot map, and falls back for ~N repeats or >32 keys", () => {
    const { utterances } = makeTranscript(30);
    const base = buildScriptBase({
      utterances,
      boundaries: [],
      person: (id, sp) => ({ name: sp || id, colorIndex: 0 }),
    });
    const host = {
      model: base,
      texts: [],
      silent: new Set<number>(),
      unsure: [],
      cutAway: new Set<string>(),
      hasWords: true,
    };
    const buildIndexSpy = vi.spyOn(scriptModelIndexModule, "getTurnsWordIndex");
    const directApplied = applyWaitingMarks(
      host,
      new Map([
        ["t0:src0:1", { verb: "cut" as const, suggestion: false }],
        ["t1:src1:2", { verb: "mute" as const, suggestion: true }],
      ]),
    );
    expect(buildIndexSpy).not.toHaveBeenCalled();
    expect(directApplied.model.turns[0]!.words[1]!.waiting).toBe("cut");
    expect(directApplied.model.turns[1]!.words[2]!.waiting).toBe("mute");
    expect(directApplied.model.turns[1]!.words[2]!.waitingSuggestion).toBe(
      true,
    );

    // Bulk (>32 keys) cleanly falls back to getTurnsWordIndex.
    const bulk = new Map(
      Array.from({ length: 35 }, (_, i) => [
        `t0:src0:${i}`,
        { verb: "cut" as const, suggestion: false },
      ]),
    );
    const bulkApplied = applyWaitingMarks(host, bulk);
    expect(buildIndexSpy).toHaveBeenCalledTimes(1);
    expect(bulkApplied.model.turns[0]!.words[0]!.waiting).toBe("cut");
    buildIndexSpy.mockRestore();
  });

  it("matches DraftWord path for zero boundaries vs inactive boundaries and preserves targets & FNV anchors", () => {
    const { utterances } = makeTranscript(10);
    const emptyBase = buildScriptBase({
      utterances,
      boundaries: [],
      person: (id, sp) => ({ name: sp || id, colorIndex: 0 }),
    });
    const inactiveBoundary: EditBoundaryView = {
      id: "eb0",
      track_id: "t0",
      timeline_join_sec: 1.0,
      has_cutaway: false,
      cutaway_word_ids: [],
    } as unknown as EditBoundaryView;
    const withInactive = buildScriptBase({
      utterances,
      boundaries: [inactiveBoundary],
      person: (id, sp) => ({ name: sp || id, colorIndex: 0 }),
    });
    expect(emptyBase.turns).toEqual(withInactive.turns);
    expect(emptyBase.refs).toEqual(withInactive.refs);
    expect(emptyBase.starts).toEqual(withInactive.starts);
    expect(
      wordsTargetOf(emptyBase, { kind: "words", anchor: 0, head: 2 }),
    ).toEqual(
      wordsTargetOf(withInactive, { kind: "words", anchor: 0, head: 2 }),
    );
    expect(
      scriptReviewSelectionOf(emptyBase, {
        kind: "transcriptRange",
        trackId: "t0",
        sourceId: "src0",
        startWordIndex: 0,
        endWordIndex: 2,
      }),
    ).toEqual({ kind: "words", anchor: 0, head: 2 });
    expect(emptyBase.turns[0]!.words[0]!.anchor).toBe(
      transcriptWordPresenceAnchor("t0", "src0", 0),
    );
  });

  it("uses Map lookup in historyStepContext and preserves first matching track label", () => {
    const ctx = historyStepContext({
      tracks: [
        sampleTrack({ id: "t1", label: "First" }),
        sampleTrack({ id: "t1", label: "Second" }),
        sampleTrack({ id: "t2", label: "" }),
      ],
    });
    expect(ctx.trackName("t1")).toBe("First");
    expect(ctx.trackName("t2")).toBeUndefined();
    expect(ctx.trackName("missing")).toBeUndefined();
  });

  it("renders HistoryPanel cleanly when unrelated project slices change", () => {
    const tracks = [sampleTrack({ id: "t1", label: "Host" })];
    const baseProject = minimalProject({
      tracks,
      clips: {
        tracks: { t1: [clipRow({ id: "c1", track_id: "t1" })] },
        clip_count: 1,
      },
      history: {
        cursor: 0,
        head_id: "e1" as HistoryEntryId,
        can_undo: false,
        can_redo: false,
        entries: [
          {
            index: 0,
            id: "e1" as HistoryEntryId,
            label: "Root",
            current: true,
          },
        ],
        groups: [
          {
            kind: "mutation",
            id: "g1" as HistoryEntryId,
            after_id: "e1" as HistoryEntryId,
            operation: "set_track_volume",
            params: { track_id: "t1", fader_db: -3 },
          },
        ],
      },
    });
    useDawStore.setState({
      project: baseProject,
      projectPath: "/tmp/h.json",
    });
    render(<HistoryPanel />);
    expect(screen.getByText(/Set Host level to −3 dB/)).toBeInTheDocument();

    // Update comments without changing history/tracks; panel still stays consistent.
    act(() =>
      useDawStore.setState({
        project: {
          ...baseProject,
          timeline_duration_sec: 1200,
        },
      }),
    );
    expect(screen.getByText(/Set Host level to −3 dB/)).toBeInTheDocument();
  });
});

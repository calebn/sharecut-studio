import { describe, expect, it } from "vitest";
import type { WaitingMark } from "../../../commands/waitingRangeEdits";
import type {
  ScriptSelection,
  ScriptTurn,
  ScriptWord,
} from "../../../system/scriptPieces";
import { pendingEditView } from "../../../test/fixtures";
import type {
  CombinedUtterance,
  EditBoundaryView,
  PendingEditView,
  Selection,
  TimelineSpan,
  TranscriptWordView,
} from "../../../types/project";
import type { ScriptHostModel } from "./scriptHostModel";
import {
  buildScriptBase,
  buildScriptModel,
  type ScriptModel,
  type ScriptWordRef,
  scriptReviewSelectionOf,
  scriptSelectionOf,
  type WordsTarget,
  withSuggestions,
  wordsTargetOf,
} from "./scriptModel";
import { getTurnsWordIndex } from "./scriptModelIndex";
import { withTrackMute } from "./scriptTrackMute";
import { applyWaitingMarks, struckWordIndices } from "./useScriptModel";

const RANGE_EDGE_SEC = 1e-3;

function naiveModelHasMark(
  model: ScriptModel,
  kind: "cut" | "suggested",
  id: string,
): boolean {
  return model.turns.some((turn) =>
    turn.words.some((w) => w.mark?.kind === kind && w.mark.id === id),
  );
}

function naiveRangeSelectionOf(
  model: ScriptModel,
  selection: Extract<Selection, { kind: "range" }>,
): ScriptSelection | null {
  const { intervals, track_ids: tracks } = selection.target;
  let first: number | undefined;
  let last: number | undefined;
  for (let at = 0; at < model.refs.length; at++) {
    const ref = model.refs[at];
    const time = model.timeOf(at);
    if (!ref || !time || model.isCut(at) || !tracks.includes(ref.trackId))
      continue;
    if (
      !intervals.some(
        (r) =>
          time.start >= r.start - RANGE_EDGE_SEC &&
          time.end <= r.end + RANGE_EDGE_SEC,
      )
    )
      continue;
    first ??= at;
    last = at;
  }
  return first === undefined || last === undefined
    ? null
    : { kind: "words", anchor: first, head: last };
}

function naivePlaysInOrder(
  model: ScriptModel,
  lo: number,
  hi: number,
  span: TimelineSpan,
): boolean {
  const lane = (at: number) => {
    const ref = model.refs[at];
    return ref && `${ref.trackId}:${ref.sourceId ?? ""}`;
  };
  let turn = Number.NEGATIVE_INFINITY;
  for (let from = 0, to = 0; from < model.refs.length; from = to) {
    let counts = false;
    let ordered = true;
    let opens: number | null = null;
    let word = Number.NEGATIVE_INFINITY;
    for (to = from; to < model.refs.length && lane(to) === lane(from); to++) {
      const time = model.isCut(to) ? null : model.timeOf(to);
      if (!time) continue;
      counts ||=
        (to >= lo && to <= hi) ||
        (time.start < span.end - RANGE_EDGE_SEC &&
          time.end > span.start + RANGE_EDGE_SEC);
      ordered &&= time.start >= word - RANGE_EDGE_SEC;
      opens ??= time.start;
      word = time.start;
    }
    if (!counts || opens === null) continue;
    if (!ordered || opens < turn - RANGE_EDGE_SEC) return false;
    turn = opens;
  }
  return true;
}

function naivePlacesOf(
  model: ScriptModel,
  lo: number,
  hi: number,
): TimelineSpan[] {
  const heard = model.refs
    .flatMap((_ref, at) => {
      const time = model.isCut(at) ? null : model.timeOf(at);
      return time ? [{ ...time, chosen: at >= lo && at <= hi }] : [];
    })
    .sort((a, b) => a.start - b.start);
  const spans: TimelineSpan[] = [];
  let between: TimelineSpan[] = [];
  for (const { start, end, chosen } of heard) {
    const last = spans.at(-1);
    if (!chosen) {
      if (last && start >= last.end - RANGE_EDGE_SEC)
        between.push({ start, end });
      continue;
    }
    const apart = between.some((word) => word.end <= start + RANGE_EDGE_SEC);
    between = [];
    if (last && !apart) last.end = Math.max(last.end, end);
    else spans.push({ start, end });
  }
  return spans;
}

function naiveWordsTargetOf(
  model: ScriptModel,
  selection: { kind: "words"; anchor: number; head: number },
): WordsTarget | null {
  const lo = Math.min(selection.anchor, selection.head);
  const hi = Math.max(selection.anchor, selection.head);
  const tracks: string[] = [];
  let first: ScriptWordRef | null = null;
  let last: ScriptWordRef | null = null;
  let sameLane = true;
  let start: number | null = null;
  let end: number | null = null;
  for (let at = lo; at <= hi; at++) {
    const ref = model.refs[at];
    if (!ref) return null;
    if (model.isCut(at)) continue;
    if (!tracks.includes(ref.trackId)) tracks.push(ref.trackId);
    if (first == null) first = ref;
    last = ref;
    if (ref.trackId !== first.trackId || ref.sourceId !== first.sourceId) {
      sameLane = false;
    }
    const time = model.timeOf(at);
    if (time) {
      start = start == null ? time.start : Math.min(start, time.start);
      end = end == null ? time.end : Math.max(end, time.end);
    }
  }
  if (first == null || last == null) return null;
  if (sameLane) {
    const indices = model.refs
      .slice(lo, hi + 1)
      .flatMap((ref, at) =>
        model.isCut(lo + at) || ref.wordIndex == null ? [] : [ref.wordIndex],
      );
    if (indices.length > 0) {
      return {
        kind: "track",
        trackId: first.trackId,
        sourceId: first.sourceId,
        startWordIndex: Math.min(...indices),
        endWordIndex: Math.max(...indices),
      };
    }
  }
  if (start == null || end == null) return null;
  const whole = { start, end };
  const spans = naivePlaysInOrder(model, lo, hi, whole)
    ? [whole]
    : naivePlacesOf(model, lo, hi);
  return { kind: "time", spans, trackIds: tracks };
}

function naiveStruckIndices(
  turns: readonly ScriptTurn[],
  struck: ReadonlySet<string>,
): number[] {
  return turns.flatMap((turn) =>
    turn.words.flatMap((word) =>
      word.key !== undefined &&
      word.mark?.kind !== "muted" &&
      struck.has(word.key)
        ? [word.index]
        : [],
    ),
  );
}

const person = (trackId: string, speaker: string) => ({
  name: speaker || trackId,
  colorIndex: Number(trackId.slice(-1)) % 8,
});

function makePrng(seedInit: number) {
  let seed = seedInit;
  return () => {
    seed = (seed * 48271) % 2147483647;
    return seed / 2147483647;
  };
}

describe("scriptModelIndex parity against naive reference", () => {
  it("matches naive rangeSelectionOf, wordsTargetOf, scriptReviewSelectionOf, applyWaitingMarks, and struckWordIndices across randomized multi-track episodes", () => {
    const rand = makePrng(42);
    const trackNames = ["t0", "t1", "t2", "t3"];

    for (let run = 0; run < 50; run++) {
      const utterances: CombinedUtterance[] = [];
      const boundaries: EditBoundaryView[] = [];
      const pending: PendingEditView[] = [];
      const wordCounter = [0, 0, 0, 0];
      const hasMovedSection = run % 2 === 1;

      for (let u = 0; u < 16; u++) {
        const tIdx = Math.floor(rand() * 4);
        const trackId = trackNames[tIdx]!;
        const sourceId = rand() < 0.2 ? "take-2" : null;
        const words: TranscriptWordView[] = [];
        const baseTime =
          hasMovedSection && u >= 10 && u <= 12
            ? 1.5 + (u - 10) * 1.2
            : u * 3 + rand() * 0.4;

        for (let w = 0; w < 6; w++) {
          const wi = wordCounter[tIdx]!++;
          const isCutOut = rand() < 0.12;
          const isZeroLen = rand() < 0.08;
          const tlStart = isCutOut ? null : baseTime + w * 0.35;
          const tlEnd =
            tlStart == null ? null : isZeroLen ? tlStart : tlStart + 0.25;
          words.push({
            text: `w${wi}`,
            word_index: wi,
            start: wi * 0.5,
            end: wi * 0.5 + 0.3,
            timeline_start: tlStart,
            timeline_end: tlEnd,
            mappable: !isCutOut,
            ignored: rand() < 0.08,
            suppressed: rand() < 0.06,
          });
        }
        utterances.push({
          track_id: trackId,
          source_id: sourceId,
          speaker: `S${tIdx}`,
          start: words[0]!.start,
          end: words[words.length - 1]!.end,
          text: words.map((x) => x.text).join(" "),
          timeline_start: words[0]!.timeline_start,
          timeline_end: words[words.length - 1]!.timeline_end,
          mappable: true,
          words,
        });

        if (rand() < 0.25) {
          const cw = words[2]!;
          boundaries.push({
            id: `eb-${run}-${u}`,
            track_id: trackId,
            left_clip_id: `l-${u}`,
            right_clip_id: `r-${u}`,
            timeline_join_sec: words[1]!.timeline_end ?? baseTime,
            cutaway_source_start: cw.start,
            cutaway_source_end: cw.end,
            has_cutaway: true,
            cutaway_word_ids: [
              {
                track_id: trackId,
                source_id: sourceId,
                word_index: cw.word_index!,
                text: cw.text,
                start: cw.start,
                end: cw.end,
              },
            ],
          });
        }
      }

      for (let p = 0; p < 8; p++) {
        const tId = trackNames[Math.floor(rand() * 4)]!;
        const sStart = rand() * 35;
        pending.push(
          pendingEditView({
            id: `pe-${run}-${p}`,
            track_id: tId,
            track_ids: [tId],
            type: "cut",
            applied: false,
            source_start: sStart,
            source_end: sStart + 1.5,
          }),
        );
      }

      const rawModel = buildScriptModel({
        utterances,
        boundaries,
        pending,
        person,
      });

      // Also exercise after applyWaitingMarks and withTrackMute
      const allKeys = rawModel.turns.flatMap((t) =>
        t.words.flatMap((w) => (w.key ? [w.key] : [])),
      );
      const waiting = new Map<string, WaitingMark>();
      const struck = new Set<string>();
      for (let k = 0; k < 4 && allKeys.length > 0; k++) {
        const key = allKeys[Math.floor(rand() * allKeys.length)]!;
        waiting.set(key, {
          verb: k % 2 === 0 ? "cut" : "mute",
          suggestion: k === 0,
        });
        const key2 = allKeys[Math.floor(rand() * allKeys.length)]!;
        struck.add(key2);
      }
      const host: ScriptHostModel = {
        model: rawModel,
        texts: [],
        silent: new Set(),
        unsure: [],
        cutAway: new Set(),
        hasWords: true,
      };
      const waited = applyWaitingMarks(host, waiting);
      const muted = withTrackMute(waited, "t0");

      for (const model of [rawModel, waited.model, muted.model]) {
        // 1. scriptReviewSelectionOf pending & seam
        for (const p of pending) {
          const sel: Selection = {
            kind: "pending",
            id: p.id,
            trackId: p.track_id,
          };
          const expected = naiveModelHasMark(model, "suggested", p.id)
            ? { kind: "suggestion", id: p.id }
            : null;
          expect(scriptReviewSelectionOf(model, sel)).toEqual(expected);
        }
        expect(
          scriptReviewSelectionOf(model, {
            kind: "pending",
            id: "non-existent",
            trackId: "t0",
          }),
        ).toBeNull();
        for (const b of boundaries) {
          const sel: Selection = {
            kind: "seam",
            id: b.id,
            trackId: b.track_id,
          };
          const expected = naiveModelHasMark(model, "cut", b.id)
            ? { kind: "cut", id: b.id }
            : null;
          expect(scriptReviewSelectionOf(model, sel)).toEqual(expected);
        }
        expect(
          scriptReviewSelectionOf(model, {
            kind: "seam",
            id: "eb-missing",
            trackId: "t0",
          }),
        ).toBeNull();

        // 2. rangeSelectionOf across single & multi-intervals, including inverted interval
        for (let q = 0; q < 10; q++) {
          const start = rand() * 45;
          const end = q === 9 ? start - 5 : start + rand() * 8;
          const tracks = trackNames.filter(() => rand() < 0.6);
          const sel: Selection = {
            kind: "range",
            target: {
              track_ids: tracks,
              intervals: [
                { start, end },
                ...(rand() < 0.3
                  ? [{ start: start + 10, end: start + 13 }]
                  : []),
              ],
            } as Extract<Selection, { kind: "range" }>["target"],
          };
          expect(scriptSelectionOf(model, sel)).toEqual(
            naiveRangeSelectionOf(model, sel),
          );
        }

        // 3. wordsTargetOf across single-lane and cross-track selections
        const total = model.refs.length;
        if (total > 0) {
          for (let q = 0; q < 12; q++) {
            const anchor = Math.floor(rand() * total);
            const head = Math.floor(rand() * total);
            expect(
              wordsTargetOf(model, { kind: "words", anchor, head }),
            ).toEqual(
              naiveWordsTargetOf(model, { kind: "words", anchor, head }),
            );
          }
        }

        // 4. struckWordIndices order and muted filtering
        expect(struckWordIndices(model.turns, struck)).toEqual(
          naiveStruckIndices(model.turns, struck),
        );
      }
    }
  });
});

describe("edge cases & custom ScriptModel fallbacks", () => {
  it("handles inverted word spans, NaN intervals, and synthetic custom ScriptModel objects", () => {
    const customTurns: ScriptTurn[] = [
      {
        id: "turn-0",
        speakerId: "t0",
        speaker: { name: "A", colorIndex: 0 },
        time: "0:00",
        words: [
          { index: 0, key: "dup", text: "first" },
          { index: 1, key: "m", text: "muted", mark: { kind: "muted" } },
          { index: 2, key: "dup", text: "second" },
          {
            index: 3,
            key: "s",
            text: "sug",
            mark: { kind: "suggested", id: "p1" },
          },
          {
            index: 4,
            key: "c",
            text: "cut",
            mark: { kind: "cut", id: "eb1", seconds: 1 },
          },
        ] satisfies ScriptWord[],
      },
    ];
    const spans = [
      { start: 10, end: 5 }, // inverted word span
      { start: 6, end: 6 }, // zero-length span
      { start: 7, end: 8 },
      { start: 9, end: 10 },
      null,
    ];
    const refs: ScriptWordRef[] = [
      { trackId: "t0", sourceId: null, wordIndex: 0 },
      { trackId: "t0", sourceId: null, wordIndex: 1 },
      { trackId: "t1", sourceId: null, wordIndex: 0 },
      { trackId: "t1", sourceId: null, wordIndex: 1 },
      { trackId: "t1", sourceId: null, wordIndex: -1 },
    ];
    const customModel: ScriptModel = {
      turns: customTurns,
      refs,
      indexOf: () => undefined,
      seekSecOf: (i) => spans[i]?.start ?? null,
      timeOf: (i) => spans[i] ?? null,
      isCut: (i) => i === 4,
      starts: [0, 1, 2, 3, 4],
    };

    // Custom ScriptModel without buildScriptBase uses fallback for modelHasMark
    expect(
      scriptReviewSelectionOf(customModel, {
        kind: "pending",
        id: "p1",
        trackId: "t1",
      }),
    ).toEqual({ kind: "suggestion", id: "p1" });
    expect(
      scriptReviewSelectionOf(customModel, {
        kind: "seam",
        id: "eb1",
        trackId: "t1",
      }),
    ).toEqual({ kind: "cut", id: "eb1" });
    expect(
      scriptReviewSelectionOf(customModel, {
        kind: "pending",
        id: "missing",
        trackId: "t1",
      }),
    ).toBeNull();

    // Inverted word span + NaN interval matches naive
    const rangeSel: Extract<Selection, { kind: "range" }> = {
      kind: "range",
      target: {
        track_ids: ["t0", "t1"],
        intervals: [
          { start: Number.NaN, end: 20 },
          { start: 5, end: 6 },
        ],
      } as Extract<Selection, { kind: "range" }>["target"],
    };
    expect(scriptSelectionOf(customModel, rangeSel)).toEqual(
      naiveRangeSelectionOf(customModel, rangeSel),
    );

    // Non-finite time falls back to naive cleanly
    const nanModel: ScriptModel = {
      ...customModel,
      timeOf: (i) =>
        i === 0 ? { start: Number.NaN, end: 1 } : (spans[i] ?? null),
    };
    expect(
      wordsTargetOf(nanModel, { kind: "words", anchor: 0, head: 3 }),
    ).toEqual(
      naiveWordsTargetOf(nanModel, { kind: "words", anchor: 0, head: 3 }),
    );

    // Duplicate keys in custom turns work for both struckWordIndices and applyWaitingMarks
    expect(struckWordIndices(customTurns, new Set(["m", "dup"]))).toEqual([
      0, 2,
    ]);
    const waited = applyWaitingMarks(
      {
        model: customModel,
        texts: [],
        silent: new Set(),
        unsure: [],
        cutAway: new Set(),
        hasWords: true,
      },
      new Map([["dup", { verb: "cut", suggestion: true }]]),
    );
    expect(waited.model.turns[0]!.words[0]!.waiting).toBe("cut");
    expect(waited.model.turns[0]!.words[2]!.waitingSuggestion).toBe(true);
  });

  it("shares the word-key index across withSuggestions while reading updated marks live", () => {
    const base = buildScriptBase({
      utterances: [
        {
          track_id: "t0",
          source_id: null,
          speaker: "Host",
          start: 0,
          end: 2,
          text: "muted plain",
          timeline_start: 0,
          timeline_end: 2,
          mappable: true,
          words: [
            {
              text: "muted",
              word_index: 0,
              start: 0,
              end: 0.8,
              timeline_start: 0,
              timeline_end: 0.8,
              mappable: true,
              ignored: true,
            },
            {
              text: "plain",
              word_index: 1,
              start: 1.0,
              end: 1.8,
              timeline_start: 1.0,
              timeline_end: 1.8,
              mappable: true,
            },
          ],
        },
      ],
      boundaries: [],
      person: () => ({ name: "Host", colorIndex: 0 }),
    });
    const baseIndex = getTurnsWordIndex(base.turns);
    const suggested = withSuggestions(base, [
      pendingEditView({
        id: "p-over-muted",
        type: "cut",
        track_id: "t0",
        track_ids: ["t0"],
        source_start: 0.1,
        source_end: 0.7,
        applied: false,
      }),
    ]);
    expect(suggested.turns).not.toBe(base.turns);
    expect(getTurnsWordIndex(suggested.turns)).toBe(baseIndex);
    const key0 = base.turns[0]!.words[0]!.key!;
    expect(struckWordIndices(base.turns, new Set([key0]))).toEqual([]);
    expect(struckWordIndices(suggested.turns, new Set([key0]))).toEqual([0]);
  });
});

import { describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import type { CombinedUtterance, TranscriptWordView } from "../types/project";
import { applyDocumentSnapshot } from "./applyDocumentUpdate";
import { resetDocumentAuthority } from "./authorityState";
import { resetDocumentSeqForTests } from "./cursor";
import { utteranceSourceKey } from "./projectPatch";
import { reuseByKey } from "./reuseUnchanged";
import {
  applyWordsOp,
  type Clock,
  factsByRev,
  seatWords,
  type TranscriptWords,
  type WireRow,
  type WordFact,
  type WordsOp,
} from "./seatWords";
import {
  sameRow,
  sameRowHeader,
  transcriptRowHeader,
} from "./transcriptRowHeader";

function buildMultiTrackFixture(
  utterancesPerTrack: number,
  wordsPerUtterance: number,
) {
  const trackIds = ["t1", "t2", "t3", "t4"] as const;
  const rows: WireRow[] = [];
  const runs: [number, number, number][][] = [];
  const perTrackFacts: WordFact[][] = [[], [], [], []];
  const perTrackSpans: [number, number, number, number][][] = [[], [], [], []];
  let tlSec = 0;

  for (let u = 0; u < utterancesPerTrack * trackIds.length; u += 1) {
    const slot = u % trackIds.length;
    const trackId = trackIds[slot]!;
    const facts = perTrackFacts[slot]!;
    const first = facts.length;
    const uTlStart = tlSec;
    const texts: string[] = [];
    for (let w = 0; w < wordsPerUtterance; w += 1) {
      const ws = tlSec;
      const we = ws + 0.3;
      tlSec = we + 0.05;
      const text = `w${slot}_${first + w}`;
      texts.push(text);
      facts.push([text, ws + 10, we + 10, 0.9, w % 3 === 0 ? 1 : 0]);
    }
    perTrackSpans[slot]!.push([uTlStart, uTlStart + 10, tlSec + 10, 1]);
    runs.push([[slot, first, wordsPerUtterance]]);
    rows.push({
      track_id: trackId,
      source_id: null,
      speaker: `Speaker ${slot + 1}`,
      start: uTlStart + 10,
      end: tlSec + 10,
      timeline_start: uTlStart,
      timeline_end: tlSec,
      text: texts.join(" "),
      mappable: true,
    } as WireRow);
  }

  const words: TranscriptWords = {
    detail: "full",
    runs,
    recordings: trackIds.map((id, slot) => ({
      track_id: id,
      source_id: null,
      rev: `rev_${id}_0`,
      clock: {
        kind: "clips",
        played: perTrackSpans[slot]!,
        main: perTrackSpans[slot]!,
      },
      facts: perTrackFacts[slot]!,
    })),
  };

  return { rows, words };
}

function withHeaderOrigin(utterances: readonly CombinedUtterance[]) {
  const headerOrigin = new WeakMap<WireRow, CombinedUtterance>();
  const headers = utterances.map((u) => {
    const header = transcriptRowHeader(u);
    headerOrigin.set(header, u);
    return header;
  });
  return { headers, headerOrigin };
}

describe("incremental seatWords & transcriptRowHeader parity", () => {
  it("reuses exact previous array and facts arrays on empty splices", () => {
    const { rows, words } = buildMultiTrackFixture(5, 4);
    const prev = seatWords(rows, words);
    const held = factsByRev(words);

    const op: WordsOp = {
      type: "words",
      section: "words",
      parent: null,
      detail: "full",
      runs: words.runs,
      recordings: words.recordings.map((r) => ({
        track_id: r.track_id,
        source_id: r.source_id,
        rev: r.rev,
        clock: r.clock,
        base_rev: r.rev,
        splices: [],
      })),
    };
    const nextWords = applyWordsOp(held, op);
    expect(nextWords.recordings[0]!.facts).toBe(words.recordings[0]!.facts);

    const { headers, headerOrigin } = withHeaderOrigin(prev);
    const next = seatWords(headers, nextWords, {
      previous: prev,
      keyOf: utteranceSourceKey,
      headerOrigin,
    });
    expect(next).toBe(prev);
  });

  it("re-seats only the changed utterance on a single-word edit and preserves exact parity", () => {
    const { rows, words } = buildMultiTrackFixture(10, 6);
    const prev = seatWords(rows, words);
    const { headers, headerOrigin } = withHeaderOrigin(prev);

    const targetRow = 12; // track t1, 4th utterance on t1
    const [targetSlot, targetFirst] = words.runs[targetRow]![0]!;
    const nextFacts = words.recordings[targetSlot]!.facts.slice();
    const oldFact = nextFacts[targetFirst + 2]!;
    nextFacts[targetFirst + 2] = ["corrected", oldFact[1], oldFact[2], 0.99, 0];

    const nextWords: TranscriptWords = {
      ...words,
      recordings: words.recordings.map((r, slot) =>
        slot === targetSlot ? { ...r, rev: "rev_t1_1", facts: nextFacts } : r,
      ),
    };

    const incremental = seatWords(headers, nextWords, {
      previous: prev,
      keyOf: utteranceSourceKey,
      headerOrigin,
    });
    const baseline = reuseByKey(
      prev,
      seatWords(headers, nextWords),
      utteranceSourceKey,
      sameRow,
    );

    expect(incremental).toStrictEqual(baseline);
    for (let i = 0; i < prev.length; i += 1) {
      if (i === targetRow) {
        expect(incremental[i]).not.toBe(prev[i]);
      } else {
        expect(incremental[i]).toBe(prev[i]);
      }
    }
  });

  it("reuses unaffected utterances even when the recording clock shifts later clips", () => {
    const { rows, words } = buildMultiTrackFixture(10, 5);
    const prev = seatWords(rows, words);
    const { headers, headerOrigin } = withHeaderOrigin(prev);

    const nextWords: TranscriptWords = {
      ...words,
      recordings: words.recordings.map((r, slot) => {
        if (slot !== 0 || r.clock.kind !== "clips") return r;
        const played = r.clock.played!.map((s, idx) =>
          idx >= 5
            ? ([s[0] - 0.5, s[1], s[2], s[3]] as [
                number,
                number,
                number,
                number,
              ])
            : s,
        );
        return {
          ...r,
          clock: { kind: "clips", played, main: played },
        };
      }),
    };

    const incremental = seatWords(headers, nextWords, {
      previous: prev,
      keyOf: utteranceSourceKey,
      headerOrigin,
    });
    const baseline = reuseByKey(
      prev,
      seatWords(headers, nextWords),
      utteranceSourceKey,
      sameRow,
    );

    expect(incremental).toStrictEqual(baseline);
    for (let i = 0; i < prev.length; i += 1) {
      const slot = i % 4;
      const onT1Index = Math.floor(i / 4);
      if (slot === 0 && onT1Index >= 5) {
        expect(incremental[i]).not.toBe(prev[i]);
      } else {
        expect(incremental[i]).toBe(prev[i]);
      }
    }
  });

  it("handles fixed clocks, detail switches, header edits, and duplicate keys with exact parity", () => {
    const { rows, words } = buildMultiTrackFixture(3, 3);
    const fixedWords: TranscriptWords = {
      ...words,
      recordings: words.recordings.map((r) => ({
        ...r,
        clock: {
          kind: "fixed",
          times: r.facts.map(
            (f) => [f![1] - 10, f![2] - 10] as [number, number],
          ),
        } satisfies Clock,
      })),
    };
    const prev = seatWords(rows, fixedWords);

    // 1. Change one fixed-clock word time to null
    const { headers, headerOrigin } = withHeaderOrigin(prev);
    const changedFixed: TranscriptWords = {
      ...fixedWords,
      recordings: fixedWords.recordings.map((r, slot) => {
        if (slot !== 1 || r.clock.kind !== "fixed") return r;
        const times = r.clock.times.slice();
        times[4] = null;
        return { ...r, clock: { kind: "fixed", times } };
      }),
    };
    const afterFixed = seatWords(headers, changedFixed, {
      previous: prev,
      keyOf: utteranceSourceKey,
      headerOrigin,
    });
    expect(afterFixed[5]).not.toBe(prev[5]); // slot 1, 2nd utterance (words 3..5)
    expect(afterFixed[5]!.words![1]!.mappable).toBe(false);
    expect(afterFixed[1]).toBe(prev[1]);

    // 2. Detail switch from full to reading must re-seat every row
    const readingWords: TranscriptWords = {
      detail: "reading",
      runs: fixedWords.runs,
      recordings: fixedWords.recordings.map((r) => ({
        ...r,
        facts: r.facts.map((f) => [f![0], f![1], f![2]]),
      })),
    };
    const afterReading = seatWords(headers, readingWords, {
      previous: prev,
      keyOf: utteranceSourceKey,
      headerOrigin,
    });
    expect(afterReading).toStrictEqual(seatWords(headers, readingWords));
    expect(afterReading[0]).not.toBe(prev[0]);

    // 3. Duplicate utteranceSourceKey parity with reuseByKey
    const dupRows = [rows[0]!, { ...rows[0]! }];
    const dupWords: TranscriptWords = {
      detail: "full",
      runs: [fixedWords.runs[0]!, fixedWords.runs[0]!],
      recordings: fixedWords.recordings,
    };
    const prevDup = seatWords(dupRows, dupWords);
    const dupHeaders = withHeaderOrigin(prevDup);
    const nextDup = seatWords(dupHeaders.headers, dupWords, {
      previous: prevDup,
      keyOf: utteranceSourceKey,
      headerOrigin: dupHeaders.headerOrigin,
    });
    expect(nextDup[0]).toBe(prevDup[1]);
    expect(nextDup[1]).toBe(prevDup[1]);
  });

  it("still validates unknown recordings and holes when reuse is provided, and handles NaN", () => {
    const { rows, words } = buildMultiTrackFixture(2, 3);
    const prev = seatWords(rows, words);
    const { headers, headerOrigin } = withHeaderOrigin(prev);

    const holeWords: TranscriptWords = {
      ...words,
      recordings: words.recordings.map((r, s) =>
        s === 0
          ? { ...r, facts: r.facts.map((f, idx) => (idx === 1 ? null : f)) }
          : r,
      ),
    };
    expect(() =>
      seatWords(headers, holeWords, {
        previous: prev,
        keyOf: utteranceSourceKey,
        headerOrigin,
      }),
    ).toThrow("a run names a hole");

    const badSlotWords: TranscriptWords = {
      ...words,
      runs: [[[9, 0, 1]], ...words.runs.slice(1)],
    };
    expect(() =>
      seatWords(headers, badSlotWords, {
        previous: prev,
        keyOf: utteranceSourceKey,
        headerOrigin,
      }),
    ).toThrow("unknown recording");

    // NaN never falsely passes sameRow/sameRowHeader/canReuseSeatedRow
    const nanRowA = { ...prev[0]!, timeline_start: Number.NaN };
    const nanRowB = { ...prev[0]!, timeline_start: Number.NaN };
    expect(sameRow(nanRowA, nanRowB)).toBe(false);
    expect(sameRowHeader(nanRowA, nanRowB)).toBe(false);
  });

  it("preserves exact own-key semantics in sameRow and sameRowHeader", () => {
    const { rows, words } = buildMultiTrackFixture(1, 2);
    const seated = seatWords(rows, words);
    const base = seated[0]!;
    const clone = structuredClone(base);
    expect(sameRow(base, clone)).toBe(true);
    expect(sameRowHeader(base, clone)).toBe(true);

    // Extra word property must fail sameRow
    const extraWordField: CombinedUtterance = {
      ...clone,
      words: [
        { ...clone.words![0]!, custom: 1 } as TranscriptWordView,
        clone.words![1]!,
      ],
    };
    expect(sameRow(base, extraWordField)).toBe(false);
    expect(sameRowHeader(base, extraWordField)).toBe(true);

    // Explicit undefined own property vs absent property must fail
    const withUndefined = { ...clone, extra: undefined } as CombinedUtterance;
    expect(sameRowHeader(base, withUndefined)).toBe(false);
    expect(sameRow(base, withUndefined)).toBe(false);
  });

  it("applies a delta.words update through applyDocumentSnapshot reusing unchanged rows", () => {
    resetDocumentSeqForTests();
    const path = "/tmp/incremental-seat.json";
    resetDocumentAuthority(path);
    const { rows, words } = buildMultiTrackFixture(4, 3);
    const initial = minimalProject({
      transcript: {
        utterances: rows as unknown as CombinedUtterance[],
        words,
      } as unknown as NonNullable<
        ReturnType<typeof minimalProject>["transcript"]
      >,
    });
    const tok1 = "a".repeat(64);
    useDawStore.getState().hydrate(path, minimalProject());
    applyDocumentSnapshot({
      server_seq: 1,
      state_token: tok1,
      project: initial,
    });
    const before = useDawStore.getState().project!.transcript!.utterances;

    const tok2 = "b".repeat(64);
    applyDocumentSnapshot({
      server_seq: 2,
      state_token: tok2,
      delta: {
        base_seq: 1,
        base_token: tok1,
        projection: "full",
        audience: "host",
        operations: [
          {
            type: "words",
            section: "words",
            parent: null,
            detail: "full",
            runs: words.runs,
            recordings: words.recordings.map((r, slot) =>
              slot === 0
                ? {
                    track_id: r.track_id,
                    source_id: r.source_id,
                    rev: "rev_t1_after",
                    clock: r.clock,
                    base_rev: r.rev,
                    splices: [
                      {
                        index: 1,
                        delete: 1,
                        insert: [
                          ["fixed", r.facts[1]![1], r.facts[1]![2], 1, 0],
                        ],
                      },
                    ],
                  }
                : {
                    track_id: r.track_id,
                    source_id: r.source_id,
                    rev: r.rev,
                    clock: r.clock,
                    base_rev: r.rev,
                    splices: [],
                  },
            ),
          },
        ],
      },
    });

    const after = useDawStore.getState().project!.transcript!.utterances;
    expect(after[0]).not.toBe(before[0]);
    expect(after[0]!.words![1]!.text).toBe("fixed");
    for (let i = 1; i < before.length; i += 1) {
      expect(after[i]).toBe(before[i]);
    }
  });

  it("matches full seatWords output across 3h scale (2,400 utterances, 30,000 words)", () => {
    const { rows, words } = buildMultiTrackFixture(600, 12); // 2,400 utterances, 28,800 words
    const prev = seatWords(rows, words);
    const { headers, headerOrigin } = withHeaderOrigin(prev);

    const nextWords: TranscriptWords = {
      ...words,
      recordings: words.recordings.map((r, slot) => {
        if (slot !== 2) return r;
        const facts = r.facts.slice();
        const target = facts[3600]!;
        facts[3600] = ["edited_3h", target[1], target[2], 1, 0];
        return { ...r, rev: "rev_t3_1", facts };
      }),
    };

    const actual = seatWords(headers, nextWords, {
      previous: prev,
      keyOf: utteranceSourceKey,
      headerOrigin,
    });
    const expected = seatWords(headers, nextWords);
    expect(actual).toStrictEqual(expected);

    let reused = 0;
    for (let i = 0; i < prev.length; i += 1) {
      if (actual[i] === prev[i]) reused += 1;
    }
    expect(reused).toBe(prev.length - 1);
  });
});

import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  applyWordsOp,
  factsByRev,
  parseTranscriptWords,
  seatWords,
  type TranscriptWords,
  type WireRow,
  type WordFact,
  type WordsOp,
} from "./seatWords";

type Case = {
  utterances: WireRow[];
  words: unknown;
  expected: unknown[];
};
// Written and kept true by tests/test_transcript_word_recordings.py from the current word view.
const fixture = JSON.parse(
  readFileSync(
    `${process.cwd()}/../../tests/fixtures/transcript_words/cases.json`,
    "utf-8",
  ),
) as {
  cases: Record<string, Case>;
  op: { before: TranscriptWords; op: WordsOp; after: TranscriptWords };
  reading_op: { before: TranscriptWords; op: WordsOp; after: TranscriptWords };
};

function seated(found: Case) {
  const words = parseTranscriptWords({
    utterances: found.utterances,
    words: found.words,
  });
  return seatWords(found.utterances, words);
}

const teaser = fixture.cases["teaser/host"] as Case;
const parsed = () => structuredClone(teaser.words) as TranscriptWords;

describe("seatWords", () => {
  it.each(Object.keys(fixture.cases))(
    "seats %s as the word view did",
    (name) => {
      const found = fixture.cases[name] as Case;
      const rows = seated(found);
      expect(rows.map((row) => row.words)).toStrictEqual(found.expected);
      expect(
        rows.map((row) => {
          const { words: _words, ...rest } = row;
          return rest;
        }),
      ).toStrictEqual(found.utterances);
    },
  );

  it("refuses runs that do not match the rows", () => {
    expect(() => seatWords([], parsed())).toThrow("runs length");
  });

  it.each([
    ["a hole", [0, 99, 1], "hole"],
    ["an unknown recording", [9, 0, 1], "unknown recording"],
  ] as const)("refuses a run that names %s", (_, run, message) => {
    const words = parsed();
    words.runs[0] = [[...run]];
    expect(() => seatWords(teaser.utterances, words)).toThrow(message);
  });
});

describe("parseTranscriptWords", () => {
  it("refuses a wire row that holds words", () => {
    const utterances = [{ ...teaser.utterances[0], words: [] }];
    expect(() =>
      parseTranscriptWords({ utterances, words: teaser.words }),
    ).toThrow("a wire row holds words");
  });

  it.each([
    ["no words", undefined],
    ["an unknown detail", { ...parsed(), detail: "all" }],
    ["a short run", { ...parsed(), runs: [[[0, 0]]] }],
    ["a text time", withFact(["hi", "0", 1, null, 0])],
    ["a fact of the wrong size", withFact(["hi", 0, 1])],
  ])("refuses %s", (_, words) => {
    expect(() => parseTranscriptWords({ utterances: [], words })).toThrow(
      "Invalid transcript words",
    );
  });
});

function withFact(fact: unknown) {
  const words = parsed();
  (words.recordings[0] as { facts: unknown[] }).facts[0] = fact;
  return words;
}

describe("applyWordsOp", () => {
  const { before, op, after } = fixture.op;
  const held = new Map(
    before.recordings.map((r) => [r.rev, r.facts as (WordFact | null)[]]),
  );

  it("rebuilds the words the server holds", () => {
    const { unheard, ...sent } = after as typeof after & {
      unheard: number[][];
    };
    expect(unheard).toHaveLength(sent.runs.length);
    expect(applyWordsOp(held, op)).toStrictEqual(sent);
  });

  it("rebuilds the words of a link that only reads", () => {
    const edit = fixture.reading_op;
    const words = edit.before as TranscriptWords;
    expect(applyWordsOp(factsByRev(words), edit.op as WordsOp)).toStrictEqual(
      edit.after,
    );
  });

  it("refuses a predecessor it does not hold", () => {
    expect(() => applyWordsOp(new Map(), op)).toThrow("unknown base_rev");
  });

  const splice = (edit: object) => ({
    recordings: [
      {
        ...op.recordings[0],
        splices: [{ index: 0, delete: 0, insert: [], ...edit }],
      },
      ...op.recordings.slice(1),
    ],
  });

  it.each([
    ["a splice past the end", splice({ delete: 999 }), "splice range"],
    ["a negative delete", splice({ index: 2, delete: -2 }), "not a count"],
    ["a missing delete", splice({ delete: undefined }), "not a number"],
    [
      "an inserted text time",
      splice({ insert: [["hi", "0", 1, null, 0]] }),
      "not a number",
    ],
    ["a fractional run", { runs: [[[0, 0, 1.5]]] }, "not a count"],
    [
      "a bad fact in a new recording",
      {
        recordings: [
          { ...after.recordings[0], facts: [["hi", 0, 1]] },
          ...op.recordings.slice(1),
        ],
      },
      "list length",
    ],
    [
      "a fixed clock of the wrong length",
      {
        recordings: [
          { ...op.recordings[0], clock: { kind: "fixed", times: [] } },
          ...op.recordings.slice(1),
        ],
      },
      "list length",
    ],
  ])("refuses %s", (_, changed, message) => {
    expect(() =>
      applyWordsOp(held, { ...op, ...changed } as unknown as WordsOp),
    ).toThrow(message);
  });
});

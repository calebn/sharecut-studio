import { describe, expect, it } from "vitest";
import { transcriptWordPresenceAnchor } from "../../../presence/anchors";
import type {
  CombinedUtterance,
  EditBoundaryView,
  PendingEditView,
  Selection,
  TranscriptWordView,
} from "../../../types/project";
import {
  buildScriptModel,
  type ScriptModelInput,
  scriptSelectionOf,
  speakerColorIndex,
  wordBefore,
  wordKey,
  wordsTargetOf,
} from "./scriptModel";

function word(
  text: string,
  wordIndex: number,
  start: number,
  extra: Partial<TranscriptWordView> = {},
): TranscriptWordView {
  return {
    text,
    word_index: wordIndex,
    start,
    end: start + 0.4,
    timeline_start: start,
    timeline_end: start + 0.4,
    mappable: true,
    ...extra,
  };
}

function utterance(
  trackId: string,
  speaker: string,
  words: TranscriptWordView[],
  extra: Partial<CombinedUtterance> = {},
): CombinedUtterance {
  return {
    track_id: trackId,
    source_id: null,
    speaker,
    start: words[0]?.start ?? 0,
    end: words[words.length - 1]?.end ?? 0,
    text: words.map((w) => w.text).join(" "),
    timeline_start: words[0]?.timeline_start ?? null,
    timeline_end: words[words.length - 1]?.timeline_end ?? null,
    mappable: true,
    words,
    ...extra,
  };
}

const person = (trackId: string, speaker: string) => ({
  name: speaker || trackId,
  colorIndex: trackId === "host" ? 0 : 1,
});

const NONE = { boundaries: [], pending: [], person };

function input(
  utterances: CombinedUtterance[],
  extra: Partial<ScriptModelInput> = {},
): ScriptModelInput {
  return { ...NONE, utterances, ...extra };
}

const HOST = utterance("host", "Maya", [
  word("Welcome", 0, 12),
  word("back", 1, 12.5),
  word("friends", 2, 13),
]);
const GUEST = utterance("guest", "Anneke", [
  word("Thanks", 0, 20),
  word("so", 1, 20.5),
  word("much", 2, 21),
]);

describe("buildScriptModel", () => {
  it("turns utterances into turns with window indices and project refs", () => {
    const model = buildScriptModel(input([HOST, GUEST]));
    expect(model.turns).toHaveLength(2);
    expect(model.turns[0]?.words.map((w) => [w.index, w.text])).toEqual([
      [0, "Welcome"],
      [1, "back"],
      [2, "friends"],
    ]);
    expect(model.turns[1]?.words[0]?.index).toBe(3);
    expect(model.refs[3]).toEqual({
      trackId: "guest",
      sourceId: null,
      wordIndex: 0,
    });
    expect(model.turns[0]?.words[0]?.key).toBe("host::0");
  });

  it("gives each project word the presence anchor other people's cursors look for", () => {
    const model = buildScriptModel(input([HOST, GUEST]));
    expect(model.turns[1]?.words[2]?.anchor).toBe(
      transcriptWordPresenceAnchor("guest", null, 2),
    );
    const anchors = model.turns.flatMap((t) => t.words.map((w) => w.anchor));
    expect(new Set(anchors).size).toBe(6);
  });

  it("gives a word with no project index no anchor", () => {
    const loose = utterance("host", "Maya", [
      word("Hi", 0, 1, { word_index: undefined }),
    ]);
    expect(
      buildScriptModel(input([loose])).turns[0]?.words[0]?.anchor,
    ).toBeUndefined();
  });

  it("merges consecutive utterances of one speaker into one turn", () => {
    const more = utterance("host", "Maya", [word("again", 3, 14)]);
    const model = buildScriptModel(input([HOST, more, GUEST]));
    expect(model.turns).toHaveLength(2);
    expect(model.turns[0]?.words.map((w) => w.text)).toEqual([
      "Welcome",
      "back",
      "friends",
      "again",
    ]);
  });

  it("names the speaker, the start time and the pause before a turn", () => {
    const model = buildScriptModel(input([HOST, GUEST]));
    expect(model.turns[0]).toMatchObject({
      speakerId: "host",
      speaker: { name: "Maya", colorIndex: 0 },
      time: "0:12",
    });
    expect(model.turns[0]?.pauseBefore).toBeUndefined();
    expect(model.turns[1]?.pauseBefore).toBeCloseTo(20 - 13.4, 5);
  });

  it("looks a project word up by ref, and misses an unknown one", () => {
    const model = buildScriptModel(input([HOST, GUEST]));
    expect(
      model.indexOf({ trackId: "guest", sourceId: null, wordIndex: 2 }),
    ).toBe(5);
    expect(
      model.indexOf({ trackId: "guest", sourceId: "x", wordIndex: 2 }),
    ).toBeUndefined();
  });

  it("gives the seek time and span of a word, and none for a cut-away word", () => {
    const cutAway = utterance(
      "host",
      "Maya",
      [word("um", 3, 15, { mappable: false, timeline_start: null })],
      { mappable: false },
    );
    const model = buildScriptModel(input([HOST, cutAway]));
    expect(model.seekSecOf(1)).toBe(12.5);
    expect(model.timeOf(1)).toEqual({ start: 12.5, end: 12.9 });
    expect(model.seekSecOf(3)).toBeNull();
    expect(model.timeOf(3)).toBeNull();
  });

  it("flags unsure words and mutes ignored and suppressed ones", () => {
    const flagged = utterance("host", "Maya", [
      word("maybe", 0, 1, { unsure: true }),
      word("skip", 1, 2, { ignored: true }),
      word("gone", 2, 3, { suppressed: true, unsure: true }),
      word("plain", 3, 4),
    ]);
    const words = buildScriptModel(input([flagged])).turns[0]?.words ?? [];
    expect(words[0]).toMatchObject({ lowConfidence: true });
    expect(words[0]?.mark).toBeUndefined();
    expect(words[1]?.mark).toEqual({ kind: "muted" });
    expect(words[2]?.mark).toEqual({ kind: "muted" });
    expect(words[2]?.lowConfidence).toBeUndefined();
    expect(words[3]?.mark).toBeUndefined();
    expect(words[3]?.lowConfidence).toBeUndefined();
  });

  it("flags suspect-hallucination words apart from unsure ones", () => {
    const flagged = utterance("host", "Maya", [
      word("ghost", 0, 1, { suspect_hallucination: true }),
      word("both", 1, 2, { suspect_hallucination: true, unsure: true }),
      word("muted", 2, 3, { suspect_hallucination: true, ignored: true }),
      word("gone", 3, 4, { suspect_hallucination: true, suppressed: true }),
      word("plain", 4, 5),
    ]);
    const words = buildScriptModel(input([flagged])).turns[0]?.words ?? [];
    expect(words[0]).toMatchObject({ hallucination: true });
    expect(words[0]?.lowConfidence).toBeUndefined();
    expect(words[1]).toMatchObject({
      hallucination: true,
      lowConfidence: true,
    });
    expect(words[2]?.hallucination).toBeUndefined();
    expect(words[3]?.hallucination).toBeUndefined();
    expect(words[4]?.hallucination).toBeUndefined();
  });

  it("passes a hand-set suppression lock through, muted or not", () => {
    const locked = utterance("host", "Maya", [
      word("held", 0, 1, { suppressed: true, audibility_locked: true }),
      word("back", 1, 2, { audibility_locked: true }),
      word("skip", 2, 3, { ignored: true, audibility_locked: true }),
      word("auto", 3, 4, { suppressed: true }),
      word("plain", 4, 5),
      word("ghost", 5, 6, {
        suspect_hallucination: true,
        audibility_locked: true,
      }),
      word("free", 6, 7, { audibility_locked: false }),
    ]);
    const words = buildScriptModel(input([locked])).turns[0]?.words ?? [];
    expect(words[0]).toMatchObject({ locked: true, mark: { kind: "muted" } });
    expect(words[1]?.locked).toBe(true);
    expect(words[1]?.mark).toBeUndefined();
    expect(words[2]?.locked).toBe(true);
    expect("locked" in (words[3] ?? {})).toBe(false);
    expect("locked" in (words[4] ?? {})).toBe(false);
    expect(words[5]).toMatchObject({ locked: true, hallucination: true });
    expect("locked" in (words[6] ?? {})).toBe(false);
  });

  it("keeps a locked word's unsure state computed as before", () => {
    const locked = utterance("host", "Maya", [
      word("maybe", 0, 1, { unsure: true, audibility_locked: true }),
      word("gone", 1, 2, {
        suppressed: true,
        unsure: true,
        audibility_locked: true,
      }),
      word("sure", 2, 3, { audibility_locked: true }),
    ]);
    const words = buildScriptModel(input([locked])).turns[0]?.words ?? [];
    expect(words[0]).toMatchObject({ locked: true, lowConfidence: true });
    expect(words[1]?.lowConfidence).toBeUndefined();
    expect(words[2]?.lowConfidence).toBeUndefined();
  });

  it("gives a cut word no lock", () => {
    const boundary = {
      id: "b1",
      track_id: "host",
      timeline_join_sec: 12.5,
      has_cutaway: true,
      cutaway_source_start: 12.5,
      cutaway_source_end: 14,
      cutaway_word_ids: [
        {
          track_id: "host",
          source_id: null,
          word_index: -3,
          text: "uh",
          start: 12.5,
          end: 12.9,
          audibility_locked: true,
        },
      ],
    } as unknown as EditBoundaryView;
    const joined = utterance("host", "Maya", [
      word("Welcome", 0, 12, { audibility_locked: true }),
      word("friends", 3, 12.5),
    ]);
    const model = buildScriptModel(input([joined], { boundaries: [boundary] }));
    const all = model.turns.flatMap((t) => t.words);
    const cut = all.filter((w) => w.mark?.kind === "cut");
    expect(cut.map((w) => w.text)).toEqual(["uh"]);
    expect("locked" in (cut[0] ?? {})).toBe(false);
    expect(all.find((w) => w.text === "Welcome")?.locked).toBe(true);
  });

  it("puts the words an applied cut took out back at its join, as cut words", () => {
    const boundary = {
      id: "b1",
      track_id: "host",
      timeline_join_sec: 12.5,
      has_cutaway: true,
      cutaway_source_start: 12.5,
      cutaway_source_end: 14,
      cutaway_word_ids: [
        {
          track_id: "host",
          source_id: null,
          word_index: -3,
          text: "uh",
          start: 12.5,
          end: 12.9,
        },
        {
          track_id: "host",
          source_id: null,
          word_index: -4,
          text: "well",
          start: 13,
          end: 13.4,
        },
      ],
    } as unknown as EditBoundaryView;
    const joined = utterance("host", "Maya", [
      word("Welcome", 0, 12),
      word("friends", 3, 12.5),
    ]);
    const model = buildScriptModel(input([joined], { boundaries: [boundary] }));
    const words = model.turns[0]?.words ?? [];
    expect(words.map((w) => w.text)).toEqual([
      "Welcome",
      "uh",
      "well",
      "friends",
    ]);
    expect(words[0]?.mark).toBeUndefined();
    expect(words[1]?.mark).toEqual({ kind: "cut", id: "b1", seconds: 1.5 });
    expect(words[2]?.mark).toEqual({ kind: "cut", id: "b1", seconds: 1.5 });
    expect(words[1]?.hallucination).toBeUndefined();
    expect(words[3]?.mark).toBeUndefined();
    expect(model.isCut(1)).toBe(true);
    expect(model.seekSecOf(1)).toBeNull();
    expect(
      model.indexOf({ trackId: "host", sourceId: null, wordIndex: 3 }),
    ).toBe(3);
    // A cut word is shown, never addressed: no cursor can land on it.
    expect(words.map((w) => w.anchor !== undefined)).toEqual([
      true,
      false,
      false,
      true,
    ]);
  });

  it("puts every cut of one long turn back at its own join, in order", () => {
    const cut = (id: string, joinSec: number, text: string, index: number) =>
      ({
        id,
        track_id: "host",
        timeline_join_sec: joinSec,
        has_cutaway: true,
        cutaway_source_start: 100 + index,
        cutaway_source_end: 100.4 + index,
        cutaway_word_ids: [
          {
            track_id: "host",
            source_id: null,
            word_index: -1 - index,
            text,
            start: 100 + index,
            end: 100.4 + index,
          },
        ],
      }) as unknown as EditBoundaryView;
    const model = buildScriptModel(
      input(
        [
          utterance("host", "Maya", [word("one", 0, 1), word("two", 1, 2)]),
          utterance("host", "Maya", [word("three", 2, 3), word("four", 3, 4)]),
        ],
        {
          boundaries: [
            cut("last", 9, "end", 13),
            cut("second", 2.45, "er", 12),
            cut("first", 2.45, "um", 11),
            cut("before", 0.2, "so", 10),
          ],
        },
      ),
    );
    expect(model.turns).toHaveLength(1);
    expect(
      model.turns[0]?.words.map((w) => [
        w.text,
        w.mark?.kind === "cut" ? w.mark.id : undefined,
      ]),
    ).toEqual([
      ["so", "before"],
      ["one", undefined],
      ["two", undefined],
      ["er", "second"],
      ["um", "first"],
      ["three", undefined],
      ["four", undefined],
      ["end", "last"],
    ]);
  });

  it("keeps a straddling word timed beside the fully cut words at its join", () => {
    const edge = word("edge", 1, 12.3, { timeline_end: 12.5 });
    const boundary: EditBoundaryView = {
      id: "b1",
      track_id: "host",
      left_clip_id: "left",
      right_clip_id: "right",
      timeline_join_sec: 12.5,
      has_cutaway: true,
      cutaway_source_start: 12.5,
      cutaway_source_end: 14,
      cutaway_word_ids: [
        {
          track_id: "host",
          source_id: null,
          word_index: -2,
          text: edge.text,
          start: edge.start,
          end: edge.end,
        },
        {
          track_id: "host",
          source_id: null,
          word_index: -3,
          text: "removed",
          start: 13,
          end: 13.4,
        },
      ],
    };
    const joined = utterance("host", "Maya", [
      edge,
      word("remaining", 3, 14, {
        timeline_start: 12.5,
        timeline_end: 12.9,
      }),
    ]);
    const model = buildScriptModel(input([joined], { boundaries: [boundary] }));
    const words = model.turns[0]?.words ?? [];
    expect(words.map((entry) => entry.text)).toEqual([
      "edge",
      "removed",
      "remaining",
    ]);
    expect(words[0]?.mark).toBeUndefined();
    expect(words[1]?.mark).toEqual({ kind: "cut", id: "b1", seconds: 1.5 });
    expect(model.timeOf(0)).toEqual({ start: 12.3, end: 12.5 });
    expect(
      model.indexOf({ trackId: "host", sourceId: null, wordIndex: 1 }),
    ).toBe(0);

    const edgeOnly = buildScriptModel(
      input([joined], {
        boundaries: [
          {
            ...boundary,
            cutaway_word_ids: boundary.cutaway_word_ids.slice(0, 1),
          },
        ],
      }),
    );
    expect(edgeOnly.turns[0]?.words[1]).toMatchObject({
      text: "",
      mark: { kind: "cut", id: "b1", seconds: 1.5, seamOnly: true },
    });
    expect(edgeOnly.refs[1]?.wordIndex).toBeNull();
    expect(edgeOnly.timeOf(1)).toBeNull();
    expect(
      wordsTargetOf(edgeOnly, { kind: "words", anchor: 0, head: 2 }),
    ).toEqual({
      kind: "track",
      trackId: "host",
      sourceId: null,
      startWordIndex: 1,
      endWordIndex: 3,
    });
  });

  it("retains a cut preview for a whole word or a different source identity", () => {
    const kept = word("edge", 1, 12.3, { timeline_end: 12.5 });
    const preview = {
      track_id: "host",
      source_id: null,
      word_index: -2,
      text: kept.text,
      start: kept.start,
      end: kept.end,
    };
    const boundary: EditBoundaryView = {
      id: "b1",
      track_id: "host",
      left_clip_id: "left",
      right_clip_id: "right",
      timeline_join_sec: 12.5,
      has_cutaway: true,
      cutaway_source_start: 12.5,
      cutaway_source_end: 14,
      cutaway_word_ids: [preview],
    };
    const joined = utterance("host", "Maya", [kept]);
    for (const distinct of [
      { ...boundary, cutaway_source_start: 12 },
      { ...boundary, cutaway_word_ids: [{ ...preview, source_id: "other" }] },
      { ...boundary, cutaway_word_ids: [{ ...preview, start: 12.2 }] },
    ]) {
      const model = buildScriptModel(
        input([joined], { boundaries: [distinct] }),
      );
      const words = model.turns[0]?.words ?? [];
      expect(words.map((entry) => entry.text)).toEqual(["edge", "edge"]);
      expect(words[0]?.mark).toBeUndefined();
      expect(words[1]?.mark?.kind).toBe("cut");
    }
  });

  it("shows a cut word once when the utterance still lists it as unmappable (boundary index -1 - i)", () => {
    const boundary = {
      id: "b1",
      track_id: "host",
      timeline_join_sec: 12.5,
      has_cutaway: true,
      cutaway_source_start: 12.5,
      cutaway_source_end: 14,
      cutaway_word_ids: [
        {
          track_id: "host",
          source_id: null,
          word_index: -2,
          text: "uh",
          start: 12.5,
          end: 12.9,
        },
        {
          track_id: "host",
          source_id: null,
          word_index: -3,
          text: "well",
          start: 13,
          end: 13.4,
        },
      ],
    } as unknown as EditBoundaryView;
    const joined = utterance("host", "Maya", [
      word("Welcome", 0, 12),
      word("uh", 1, 12.5, {
        mappable: false,
        timeline_start: null,
        timeline_end: null,
      }),
      word("well", 2, 13, {
        mappable: false,
        timeline_start: null,
        timeline_end: null,
      }),
      word("friends", 3, 14),
    ]);
    const model = buildScriptModel(input([joined], { boundaries: [boundary] }));
    const words = model.turns[0]?.words ?? [];
    expect(words.map((w) => w.text)).toEqual([
      "Welcome",
      "uh",
      "well",
      "friends",
    ]);
    expect(words.map((w) => w.mark?.kind === "cut")).toEqual([
      false,
      true,
      true,
      false,
    ]);
    // A caller that names the dropped utterance word lands on its cut word.
    for (const wordIndex of [1, 2]) {
      const ref = { trackId: "host", sourceId: null, wordIndex };
      expect(model.indexOf(ref)).toBe(wordIndex);
      expect(model.indexOf(ref, "last")).toBe(wordIndex);
    }
  });

  it("shows a primary cut word once with canonical transcript identity", () => {
    const boundary = {
      id: "b1",
      track_id: "host",
      timeline_join_sec: 12.5,
      has_cutaway: true,
      cutaway_source_start: 12.5,
      cutaway_source_end: 14,
      cutaway_word_ids: [
        {
          track_id: "host",
          source_id: null,
          word_index: -2,
          text: "uh",
          start: 12.5,
          end: 12.9,
        },
      ],
    } as unknown as EditBoundaryView;
    const other = utterance(
      "host",
      "Maya",
      [
        word("Welcome", 0, 12),
        word("uh", 1, 12.5, {
          mappable: false,
          timeline_start: null,
          timeline_end: null,
        }),
      ],
      { source_id: null },
    );
    const model = buildScriptModel(input([other], { boundaries: [boundary] }));
    expect(
      model.turns.flatMap((t) => t.words).filter((w) => w.text === "uh"),
    ).toHaveLength(1);
  });

  it("keeps an equal-index word from a different recording than the cut", () => {
    const boundary = {
      id: "b1",
      track_id: "host",
      timeline_join_sec: 12.5,
      has_cutaway: true,
      cutaway_source_start: 12.5,
      cutaway_source_end: 14,
      cutaway_word_ids: [
        {
          track_id: "host",
          source_id: "a",
          word_index: -2,
          text: "uh",
          start: 12.5,
          end: 12.9,
        },
      ],
    } as unknown as EditBoundaryView;
    const cutWord = {
      mappable: false,
      timeline_start: null,
      timeline_end: null,
    };
    const first = utterance(
      "host",
      "Maya",
      [word("Welcome", 0, 12), word("uh", 1, 12.5, cutWord)],
      { source_id: "a" },
    );
    const second = utterance(
      "host",
      "Maya",
      [word("Again", 0, 22), word("uh", 1, 22.5, cutWord)],
      { source_id: "b" },
    );
    const model = buildScriptModel(
      input([first, second], { boundaries: [boundary] }),
    );
    expect(
      model.turns.flatMap((turn) => turn.words).filter((w) => w.text === "uh"),
    ).toHaveLength(2);
    const secondIndex = model.indexOf({
      trackId: "host",
      sourceId: "b",
      wordIndex: 1,
    });
    expect(secondIndex).toBeDefined();
    expect(model.refs[secondIndex ?? -1]?.sourceId).toBe("b");
    expect(model.isCut(secondIndex ?? -1)).toBe(false);
  });

  it.each(["a", "other"])(
    "keeps a word on track %s when distinct recording identities contain colons",
    (otherTrack) => {
      const cutWord = {
        mappable: false,
        timeline_start: null,
        timeline_end: null,
      };
      const boundary = {
        id: "b1",
        track_id: "a:b",
        timeline_join_sec: 12.5,
        has_cutaway: true,
        cutaway_source_start: 12.5,
        cutaway_source_end: 14,
        cutaway_word_ids: [
          {
            track_id: "a:b",
            source_id: "c",
            word_index: -2,
            text: "uh",
            start: 12.5,
            end: 12.9,
          },
        ],
      } as unknown as EditBoundaryView;
      const first = utterance(
        "a:b",
        "Maya",
        [word("Welcome", 0, 12), word("uh", 1, 12.5, cutWord)],
        { source_id: "c" },
      );
      const second = utterance(
        otherTrack,
        "Anneke",
        [word("Again", 0, 22), word("uh", 1, 22.5, cutWord)],
        { source_id: "b:c" },
      );
      const model = buildScriptModel(
        input([first, second], { boundaries: [boundary] }),
      );
      expect(
        model.turns
          .flatMap((turn) => turn.words)
          .filter((w) => w.text === "uh"),
      ).toHaveLength(2);
      expect(model.refs).toContainEqual({
        trackId: otherTrack,
        sourceId: "b:c",
        wordIndex: 1,
      });
    },
  );

  it("resolves repeated previews to each recording's own first and last cut word", () => {
    const utterances = ["a", "b"].map((source, i) =>
      utterance(
        "host",
        "Maya",
        [
          word("before", 0, 10 + i * 10),
          word("uh", 1, 11 + i * 10, {
            mappable: false,
            timeline_start: null,
            timeline_end: null,
          }),
          word("after", 2, 12 + i * 10),
        ],
        { source_id: source },
      ),
    );
    const boundaries = ["a", "b", "a"].map(
      (source, i) =>
        ({
          id: `cut-${i}`,
          track_id: "host",
          timeline_join_sec: i === 1 ? 21 : 11,
          has_cutaway: true,
          cutaway_source_start: 11,
          cutaway_source_end: 12,
          cutaway_word_ids: [
            {
              track_id: "host",
              source_id: source,
              word_index: -2,
              text: "uh",
              start: 11,
              end: 11.4,
            },
          ],
        }) as unknown as EditBoundaryView,
    );
    const model = buildScriptModel(input(utterances, { boundaries }));
    for (const sourceId of ["a", "b"]) {
      const ref = { trackId: "host", sourceId, wordIndex: 1 };
      const previews = model.refs.flatMap((r, index) =>
        r.sourceId === sourceId && r.wordIndex === -2 ? [index] : [],
      );
      expect(previews).toHaveLength(sourceId === "a" ? 2 : 1);
      expect(model.indexOf(ref)).toBe(previews[0]);
      expect(model.indexOf(ref, "last")).toBe(previews[previews.length - 1]);
      for (const index of previews) {
        expect(model.isCut(index)).toBe(true);
        expect(model.seekSecOf(index)).toBeNull();
        expect(
          model.turns
            .flatMap((turn) => turn.words)
            .find((w) => w.index === index)?.anchor,
        ).toBeUndefined();
      }
    }
  });

  it("keeps an unmappable word the boundary does not name", () => {
    const boundary = {
      id: "b1",
      track_id: "host",
      timeline_join_sec: 12.5,
      has_cutaway: true,
      cutaway_source_start: 12.5,
      cutaway_source_end: 14,
      cutaway_word_ids: [
        {
          track_id: "host",
          source_id: null,
          word_index: -2,
          text: "uh",
          start: 12.5,
          end: 12.9,
        },
      ],
    } as unknown as EditBoundaryView;
    const joined = utterance("host", "Maya", [
      word("Welcome", 0, 12),
      word("um", 1, 12.5, {
        mappable: false,
        timeline_start: null,
        timeline_end: null,
      }),
    ]);
    const model = buildScriptModel(input([joined], { boundaries: [boundary] }));
    expect(
      model.turns.flatMap((t) => t.words).filter((w) => w.text === "um"),
    ).toHaveLength(1);
  });

  it("keeps an unmappable word that no boundary shows", () => {
    const joined = utterance("host", "Maya", [
      word("Welcome", 0, 12),
      word("gone", 1, 12.5, {
        mappable: false,
        timeline_start: null,
        timeline_end: null,
      }),
    ]);
    const model = buildScriptModel(input([joined]));
    expect((model.turns[0]?.words ?? []).map((w) => w.text)).toEqual([
      "Welcome",
      "gone",
    ]);
  });

  it("ignores a boundary with no cutaway", () => {
    const boundary = {
      id: "b2",
      track_id: "host",
      has_cutaway: false,
      cutaway_source_start: 0,
      cutaway_source_end: 0,
      cutaway_word_ids: [],
    } as unknown as EditBoundaryView;
    const words =
      buildScriptModel(input([HOST], { boundaries: [boundary] })).turns[0]
        ?.words ?? [];
    expect(words.every((w) => w.mark === undefined)).toBe(true);
  });

  it("marks the words under a pending edit as suggested, on its tracks only", () => {
    const edit = (over: Partial<PendingEditView>) =>
      ({
        id: "p1",
        track_id: "host",
        applied: false,
        source_start: 12.4,
        source_end: 13.5,
        ...over,
      }) as PendingEditView;
    const marksOf = (pending: PendingEditView[]) =>
      buildScriptModel(input([HOST, GUEST], { pending })).turns.flatMap((t) =>
        t.words.map((w) => w.mark?.kind ?? null),
      );
    expect(marksOf([edit({})])).toEqual([
      null,
      "suggested",
      "suggested",
      null,
      null,
      null,
    ]);
    expect(marksOf([edit({ applied: true })]).every((m) => m === null)).toBe(
      true,
    );
    expect(
      marksOf([edit({ track_id: "other", track_ids: ["guest"] })]).slice(0, 3),
    ).toEqual([null, null, null]);
  });

  it("marks only cut suggestions, and reads the guest track from track_ids", () => {
    const edit = (over: Partial<PendingEditView>) =>
      ({
        id: "p1",
        type: "remove",
        track_id: "host",
        applied: false,
        source_start: 20.4,
        source_end: 21.5,
        ...over,
      }) as PendingEditView;
    const marksOf = (pending: PendingEditView[]) =>
      buildScriptModel(input([HOST, GUEST], { pending }))
        .turns.flatMap((t) => t.words)
        .map((w) => w.mark?.kind ?? null);
    expect(marksOf([edit({ track_ids: ["guest"] })]).slice(3)).toEqual([
      null,
      "suggested",
      "suggested",
    ]);
    expect(
      marksOf([edit({ type: "mute", track_ids: ["guest"] })]).every(
        (m) => m === null,
      ),
    ).toBe(true);
  });

  it("lets a suggestion win over muted while keeping unfindable muted state", () => {
    const flagged = utterance("host", "Maya", [
      word("a", 0, 1, { ignored: true }),
      word("b", 1, 2, { ignored: true }),
      word("c", 2, 3),
    ]);
    const pending = [
      {
        id: "p",
        track_id: "host",
        applied: false,
        source_start: 1.9,
        source_end: 2.5,
      },
    ] as PendingEditView[];
    const words =
      buildScriptModel(input([flagged], { pending })).turns[0]?.words ?? [];
    expect(words[0]?.mark).toEqual({ kind: "muted" });
    expect(words[0]?.muted).toBe(true);
    expect(words[1]?.mark).toEqual({ kind: "suggested", id: "p" });
    expect(words[1]?.muted).toBe(true);
    expect(words[2]?.muted).toBeUndefined();
  });

  it("falls back to one token when an utterance has no word timings", () => {
    const bare = utterance("host", "Maya", [], {
      words: undefined,
      text: "Hello there",
    });
    const model = buildScriptModel(input([bare]));
    expect(model.turns[0]?.words.map((w) => w.text)).toEqual(["Hello there"]);
  });

  it("builds nothing for no utterances", () => {
    const model = buildScriptModel(input([]));
    expect(model.turns).toEqual([]);
    expect(model.refs).toEqual([]);
  });
});

describe("scriptSelectionOf", () => {
  const model = buildScriptModel(input([HOST, GUEST]));

  it("maps a transcript range to window indices", () => {
    expect(
      scriptSelectionOf(model, {
        kind: "transcriptRange",
        trackId: "guest",
        sourceId: null,
        startWordIndex: 1,
        endWordIndex: 2,
      }),
    ).toEqual({ kind: "words", anchor: 4, head: 5 });
  });

  it("is null for other selections, a missing selection or an unknown word", () => {
    expect(scriptSelectionOf(model, null)).toBeNull();
    expect(
      scriptSelectionOf(model, { kind: "track", trackId: "host" }),
    ).toBeNull();
    expect(
      scriptSelectionOf(model, {
        kind: "transcriptRange",
        trackId: "host",
        sourceId: null,
        startWordIndex: 0,
        endWordIndex: 9,
      }),
    ).toBeNull();
  });
});

describe("scriptSelectionOf across tracks", () => {
  const model = buildScriptModel(input([HOST, GUEST]));
  const range = (start: number, end: number, track_ids: string[]) =>
    ({
      kind: "range",
      target: {
        kind: "exact_range",
        intervals: [{ start, end }],
        track_ids,
        clips: [],
        media_seals: {},
      },
    }) as unknown as Selection;

  it("draws the range a cross-track selection made, from its first to its last word", () => {
    const target = wordsTargetOf(model, { kind: "words", anchor: 1, head: 4 });
    if (target?.kind !== "time") throw new Error("expected a time target");
    expect(
      scriptSelectionOf(
        model,
        range(target.spans[0]!.start, target.spans[0]!.end, [
          ...target.trackIds,
        ]),
      ),
    ).toEqual({ kind: "words", anchor: 1, head: 4 });
  });

  it("ignores words on tracks the range does not cover, and a range with no word", () => {
    expect(scriptSelectionOf(model, range(0, 1000, ["guest"]))).toMatchObject({
      anchor: 3,
    });
    expect(scriptSelectionOf(model, range(500, 600, ["host"]))).toBeNull();
  });
});

describe("wordsTargetOf", () => {
  const model = buildScriptModel(input([HOST, GUEST]));

  it("is a track range when every word is on one track", () => {
    expect(wordsTargetOf(model, { kind: "words", anchor: 2, head: 0 })).toEqual(
      {
        kind: "track",
        trackId: "host",
        sourceId: null,
        startWordIndex: 0,
        endWordIndex: 2,
      },
    );
  });

  it("is a time range over both tracks when the words cross tracks", () => {
    const target = wordsTargetOf(model, { kind: "words", anchor: 1, head: 4 });
    expect(target).toMatchObject({ kind: "time", spans: [{ start: 12.5 }] });
    expect(target?.kind === "time" && target.spans[0]?.end).toBeCloseTo(
      20.9,
      5,
    );
    expect(target?.kind === "time" && target.trackIds).toEqual([
      "host",
      "guest",
    ]);
  });

  it("is a time range across tracks, and a track range on the untimed track alone", () => {
    const cutAway = utterance(
      "guest",
      "Anneke",
      [
        word("um", 5, 15, {
          mappable: false,
          timeline_start: null,
          timeline_end: null,
        }),
      ],
      { mappable: false },
    );
    const crossing = buildScriptModel(input([HOST, cutAway]));
    expect(
      wordsTargetOf(crossing, { kind: "words", anchor: 2, head: 3 }),
    ).toMatchObject({ kind: "time", spans: [{ start: 13, end: 13.4 }] });
    expect(
      wordsTargetOf(crossing, { kind: "words", anchor: 3, head: 3 }),
    ).toMatchObject({ kind: "track", trackId: "guest" });
  });

  it("names each place the words play in after a part was moved", () => {
    // Recorded as h0-2 g0-2 h3-5 g3-5; the second exchange was moved to the start.
    const line = (track: string, first: number, at: number) =>
      utterance(
        track,
        track,
        [0, 1, 2].map((n) => word(`${track}${first + n}`, first + n, at + n)),
      );
    const moved = buildScriptModel(
      input([
        line("host", 0, 13),
        line("guest", 0, 16),
        line("host", 3, 1),
        line("guest", 3, 5),
      ]),
    );
    const crossing = { kind: "words", anchor: 5, head: 6 } as const;
    const target = wordsTargetOf(moved, crossing);
    if (target?.kind !== "time") throw new Error("expected a time target");
    expect(target.spans.map(({ start }) => start)).toEqual([1, 18]);
    const stored = {
      kind: "range",
      target: { intervals: target.spans, track_ids: target.trackIds },
    } as unknown as Selection;
    expect(scriptSelectionOf(moved, stored)).toEqual(crossing);
    const within = wordsTargetOf(moved, { kind: "words", anchor: 1, head: 4 });
    expect(within).toMatchObject({ spans: [{ start: 14 }] });
  });

  const pair = (track: string, first: number, at: number) =>
    utterance(
      track,
      track,
      [0, 1].map((n) => word(`${track}${first + n}`, first + n, at + n)),
    );
  const spansOf = (rows: ReturnType<typeof pair>[]) => {
    const target = wordsTargetOf(buildScriptModel(input(rows)), {
      kind: "words",
      anchor: 0,
      head: 3,
    });
    if (target?.kind !== "time") throw new Error("expected a time target");
    return target.spans.map(({ start }) => start);
  };

  it("leaves out a third speaker who plays between two moved turns", () => {
    expect(
      spansOf([pair("host", 0, 70), pair("guest", 0, 0), pair("third", 0, 10)]),
    ).toEqual([0, 70]);
  });

  it("leaves out a part that was moved in between two turns", () => {
    expect(
      spansOf([
        pair("host", 0, 0),
        pair("guest", 0, 20),
        pair("host", 2, 5),
        pair("guest", 2, 10),
      ]),
    ).toEqual([0, 20]);
  });

  it("does not part moved words over a word said at the same time", () => {
    expect(
      spansOf([
        pair("host", 0, 14),
        pair("guest", 0, 12.8),
        utterance("third", "third", [word("yeah", 0, 13)]),
      ]),
    ).toEqual([12.8]);
  });

  it("covers the time between when one speaker talks over the other", () => {
    const over = buildScriptModel(
      input([
        utterance("host", "Maya", [
          word("so", 0, 10),
          word("we", 1, 11),
          word("go", 2, 14),
        ]),
        utterance("guest", "Anneke", [word("yeah", 0, 12)]),
      ]),
    );
    expect(
      wordsTargetOf(over, { kind: "words", anchor: 2, head: 3 }),
    ).toMatchObject({ spans: [{ start: 12, end: 14.4 }] });
  });

  it("is null for a window the model does not hold, or cross-track words with no time", () => {
    expect(
      wordsTargetOf(model, { kind: "words", anchor: 9, head: 9 }),
    ).toBeNull();
    const untimed = buildScriptModel(
      input([
        utterance(
          "host",
          "Maya",
          [
            word("a", 0, 1, {
              mappable: false,
              timeline_start: null,
              timeline_end: null,
            }),
          ],
          { mappable: false },
        ),
        utterance(
          "guest",
          "Anneke",
          [
            word("b", 0, 2, {
              mappable: false,
              timeline_start: null,
              timeline_end: null,
            }),
          ],
          { mappable: false },
        ),
      ]),
    );
    expect(
      wordsTargetOf(untimed, { kind: "words", anchor: 0, head: 1 }),
    ).toBeNull();
  });
});

describe("words the project does not index", () => {
  const bare = (text: string) =>
    utterance("host", "Maya", [], { words: undefined, text });

  it("keys each bare row apart and never addresses it", () => {
    const model = buildScriptModel(input([bare("one"), bare("two")]));
    const keys = model.turns.flatMap((t) => t.words.map((w) => w.key));
    expect(new Set(keys).size).toBe(2);
    expect(
      model.indexOf({ trackId: "host", sourceId: null, wordIndex: 0 }),
    ).toBeUndefined();
    expect(
      wordsTargetOf(model, { kind: "words", anchor: 0, head: 1 }),
    ).toBeNull();
  });

  it("does not let a bare row take the name of a real word", () => {
    const real = utterance("host", "Maya", [word("real", 0, 1)]);
    const model = buildScriptModel(input([real, bare("rest")]));
    expect(
      model.indexOf({ trackId: "host", sourceId: null, wordIndex: 0 }),
    ).toBe(0);
    expect(
      wordsTargetOf(model, { kind: "words", anchor: 1, head: 1 }),
    ).toBeNull();
  });

  it("keys a word without an index by where it sits", () => {
    const real = utterance("host", "Maya", [word("real", 0, 1)]);
    const model = buildScriptModel(input([real, bare("rest")]));
    const keys = model.turns.flatMap((t) => t.words.map((w) => w.key));
    expect(keys).toEqual(["host::0", "host::@1"]);
  });
});

describe("a word listed three times", () => {
  it("numbers the repeats and looks up the first and last copy", () => {
    const twice = utterance("host", "Maya", [word("b", 2, 2)]);
    const model = buildScriptModel(input([twice, twice, twice]));
    const keys = model.turns.flatMap((t) => t.words.map((w) => w.key));
    const ref = { trackId: "host", sourceId: null, wordIndex: 2 };
    expect(keys).toEqual(["host::2", "host::2~2", "host::2~3"]);
    expect(model.indexOf(ref)).toBe(0);
    expect(model.indexOf(ref, "last")).toBe(2);
  });
});

describe("one word index on two recordings of a track", () => {
  it("keeps their keys, anchors and lookups apart", () => {
    const on = (source_id: string) =>
      utterance("host", "Maya", [word("b", 2, 2)], { source_id });
    const model = buildScriptModel(input([on("a"), on("b"), on("a")]));
    const words = model.turns.flatMap((t) => t.words);
    expect(words.map((w) => w.key)).toEqual([
      "host:a:2",
      "host:b:2",
      "host:a:2~2",
    ]);
    expect(words.map((w) => w.anchor)).toEqual(
      ["a", "b", "a"].map((source) =>
        transcriptWordPresenceAnchor("host", source, 2),
      ),
    );
    const ref = (sourceId: string) => ({
      trackId: "host",
      sourceId,
      wordIndex: 2,
    });
    expect(model.indexOf(ref("a"), "last")).toBe(2);
    expect(model.indexOf(ref("b"))).toBe(1);
    expect(model.indexOf(ref("b"), "last")).toBe(1);
  });
});

describe("recordings whose word keys collide", () => {
  it("still gives each word the anchor of its own track and source", () => {
    const recordings = [
      ["host", null],
      ["host", ""],
      ["a", "b:c"],
      ["a:b", "c"],
    ] as const;
    const model = buildScriptModel(
      input(
        recordings.map(([trackId, sourceId], at) =>
          utterance(trackId, "Maya", [word("hi", at, at)], {
            source_id: sourceId,
          }),
        ),
      ),
    );
    expect(model.turns.flatMap((t) => t.words.map((w) => w.anchor))).toEqual(
      recordings.map(([trackId, sourceId], at) =>
        transcriptWordPresenceAnchor(trackId, sourceId, at),
      ),
    );
  });
});

describe("a word listed under two utterances", () => {
  const model = buildScriptModel(
    input([
      utterance("host", "Maya", [word("a", 1, 1), word("b", 2, 2)]),
      utterance("host", "Maya", [word("b", 2, 2), word("c", 3, 3)]),
    ]),
  );

  it("keeps both listings, with distinct keys", () => {
    const keys = model.turns.flatMap((t) => t.words.map((w) => w.key));
    expect(new Set(keys).size).toBe(4);
  });

  it("selects from the first listing of the start to the last listing of the end", () => {
    const ref = (wordIndex: number) => ({
      trackId: "host",
      sourceId: null,
      wordIndex,
    });
    expect(model.indexOf(ref(2))).toBe(1);
    expect(model.indexOf(ref(2), "last")).toBe(2);
    expect(
      scriptSelectionOf(model, {
        kind: "transcriptRange",
        trackId: "host",
        sourceId: null,
        startWordIndex: 1,
        endWordIndex: 2,
      }),
    ).toEqual({ kind: "words", anchor: 0, head: 2 });
  });
});

describe("cut words in a selection", () => {
  it("leaves them out of a range and gives nothing for a cut alone", () => {
    const boundary = {
      id: "b1",
      track_id: "host",
      timeline_join_sec: 12.4,
      has_cutaway: true,
      cutaway_source_start: 12.4,
      cutaway_source_end: 13,
      cutaway_word_ids: [
        {
          track_id: "host",
          source_id: null,
          word_index: -2,
          text: "uh",
          start: 12.4,
          end: 12.8,
        },
      ],
    } as unknown as EditBoundaryView;
    const model = buildScriptModel(
      input(
        [utterance("host", "Maya", [word("a", 0, 12), word("b", 1, 12.5)])],
        { boundaries: [boundary] },
      ),
    );
    expect(model.turns[0]?.words.map((w) => w.text)).toEqual(["a", "uh", "b"]);
    expect(
      wordsTargetOf(model, { kind: "words", anchor: 0, head: 2 }),
    ).toMatchObject({
      kind: "track",
      startWordIndex: 0,
      endWordIndex: 1,
    });
    expect(
      wordsTargetOf(model, { kind: "words", anchor: 1, head: 1 }),
    ).toBeNull();
  });
});

describe("wordBefore", () => {
  const boundary = {
    id: "b1",
    track_id: "host",
    timeline_join_sec: 12.4,
    has_cutaway: true,
    cutaway_source_start: 12.4,
    cutaway_source_end: 13,
    cutaway_word_ids: [
      {
        track_id: "host",
        source_id: null,
        word_index: -2,
        text: "uh",
        start: 12.4,
        end: 12.8,
      },
    ],
  } as unknown as EditBoundaryView;

  it("gives the word just before the caret", () => {
    const model = buildScriptModel(input([HOST]));
    expect(wordBefore(model, 2)).toBe(1);
    expect(wordBefore(model, 1)).toBe(0);
  });

  it("is null at the start", () => {
    const model = buildScriptModel(input([HOST]));
    expect(wordBefore(model, 0)).toBeNull();
  });

  it("steps over a cut to the word before it", () => {
    const model = buildScriptModel(
      input(
        [utterance("host", "Maya", [word("a", 0, 12), word("b", 1, 12.5)])],
        { boundaries: [boundary] },
      ),
    );
    expect(model.turns[0]?.words.map((w) => w.text)).toEqual(["a", "uh", "b"]);
    expect(wordBefore(model, 2)).toBe(0);
    expect(wordBefore(model, 1)).toBe(0);
  });

  it("is null when the word before is on another track or source", () => {
    const model = buildScriptModel(input([HOST, GUEST]));
    expect(wordBefore(model, 3)).toBeNull();
    const other = buildScriptModel(
      input([
        utterance("host", "Maya", [word("a", 0, 1)], { source_id: "s1" }),
        utterance("host", "Maya", [word("b", 0, 2)], { source_id: "s2" }),
      ]),
    );
    expect(wordBefore(other, 1)).toBeNull();
  });

  it("is null when the word before has no project index", () => {
    const loose = utterance("host", "Maya", [], {
      words: undefined,
      text: "x",
    });
    const model = buildScriptModel(
      input([loose, utterance("host", "Maya", [word("b", 0, 2)])]),
    );
    expect(wordBefore(model, 1)).toBeNull();
  });
});

describe("wordKey", () => {
  it("joins track, source and index", () => {
    expect(wordKey({ trackId: "t", sourceId: "s", wordIndex: 4 })).toBe(
      "t:s:4",
    );
    expect(wordKey({ trackId: "t", sourceId: null, wordIndex: 4 })).toBe(
      "t::4",
    );
  });
});

describe("speakerColorIndex", () => {
  it("wraps after the eighth colour and keeps a missing track on the first", () => {
    expect([0, 7, 8, 9, -1].map(speakerColorIndex)).toEqual([0, 7, 0, 1, 0]);
  });
});

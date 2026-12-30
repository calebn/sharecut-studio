import { describe, expect, it } from "vitest";
import { SCRIPT_TURNS } from "../../system/scriptFixtures";
import type {
  FindHit,
  ScriptTurn,
  ScriptWord,
} from "../../system/scriptPieces";
import { at, first } from "../../test/at";
import {
  findCountText,
  findMatches,
  replacementChanges,
  replacementOk,
} from "./findMatches";

const side = (
  key: string,
  index: number,
  text: string,
  mark?: ScriptWord["mark"],
): ScriptTurn => ({
  ...first(SCRIPT_TURNS),
  words: [{ index, key, text, ...(mark ? { mark } : {}) }],
});

describe("findMatches", () => {
  it("finds a word in every turn as a span of its index", () => {
    expect(findMatches(SCRIPT_TURNS, "room", false)).toEqual([
      { indices: [13] },
      { indices: [32] },
    ]);
  });

  it("covers every word a phrase touches", () => {
    expect(findMatches(SCRIPT_TURNS, "small room", false)).toEqual([
      { indices: [12, 13] },
    ]);
    expect(findMatches(SCRIPT_TURNS, "found the microphones", false)).toEqual([
      { indices: [37, 38, 39] },
    ]);
  });

  it("matches whole words only, like the backend", () => {
    expect(findMatches(SCRIPT_TURNS, "icroph", false)).toEqual([]);
    expect(findMatches(SCRIPT_TURNS, "micro", false)).toEqual([]);
    expect(findMatches(SCRIPT_TURNS, "the", false)).toEqual([
      { indices: [3] },
      { indices: [24] },
      { indices: [31] },
      { indices: [38] },
    ]);
  });

  it("strips punctuation at the edges of the query and of each word", () => {
    expect(findMatches(SCRIPT_TURNS, "show", false)).toEqual([
      { indices: [4] },
    ]);
    expect(findMatches(SCRIPT_TURNS, "(show!)", false)).toEqual([
      { indices: [4] },
    ]);
    expect(findMatches(SCRIPT_TURNS, "...", false)).toEqual([]);
    expect(findMatches(SCRIPT_TURNS, "so um", false)).toEqual([
      { indices: [45, 46] },
    ]);
    expect(findMatches(SCRIPT_TURNS, "so you", false)).toEqual([]);
  });

  it("finds a word with either apostrophe", () => {
    const curly = [side("host:a:0", 0, "don\u2019t")];
    expect(findMatches(curly, "don't", false)).toEqual([{ indices: [0] }]);
    const straight = [side("host:a:0", 0, "don't")];
    expect(findMatches(straight, "don\u2019t", true)).toEqual([
      { indices: [0] },
    ]);
  });

  it("finds a last word that has an 's more, unless the query has it", () => {
    const texts = ["Jonn's", "dog.", "Jonn", "Smyth\u2019s", "Jonns", "JONN'S"];
    const turns = texts.map((text, at) => side(`host:a:${at}`, at, text));
    const starts = (query: string, caseSensitive = false) =>
      findMatches(turns, query, caseSensitive).map((hit) => hit.indices[0]);
    expect(starts("jonn")).toEqual([0, 2, 5]);
    expect(starts("Jonn", true)).toEqual([0, 2]);
    expect(starts("JONN", true)).toEqual([5]);
    expect(starts("jonn's")).toEqual([0, 5]);
    expect(starts("jonn smyth")).toEqual([2]);
    expect(starts("jonn dog")).toEqual([]);
  });

  it("leaves out an 's that is short for is", () => {
    const turns = ["It's", "fine", "it"].map((text, at) =>
      side(`host:a:${at}`, at, text),
    );
    expect(findMatches(turns, "it", false).map((hit) => hit.indices)).toEqual([
      [2],
    ]);
  });

  it("finds an accent typed as a character of its own", () => {
    const composed = "caf\u00e9";
    const apart = "cafe\u0301";
    for (const [said, query] of [
      [composed, apart],
      [apart, composed],
    ] as const) {
      const turns = [side("host:a:0", 0, said)];
      expect(findMatches(turns, query, true)).toEqual([{ indices: [0] }]);
    }
  });

  it("finds a word with a space before its mark, and keeps both", () => {
    const turns = [side("host:a:0", 0, "Bonjour !")];
    const hits = findMatches(turns, "bonjour", false);
    expect(hits).toEqual([{ indices: [0] }]);
    expect(replacementChanges(turns, hits, "bonjour", "Bonjour")).toEqual([]);
  });

  it("matches a phrase that ends one turn and starts the next, as the backend does", () => {
    const hits = findMatches(SCRIPT_TURNS, "one. Thanks", false);
    expect(hits).toHaveLength(1);
    expect(first(hits).indices).toHaveLength(2);
    const turnOf = (index: number) =>
      SCRIPT_TURNS.findIndex((turn) =>
        turn.words.some((word) => word.index === index),
      );
    expect(turnOf(at(first(hits).indices, 1))).toBe(
      turnOf(first(first(hits).indices)) + 1,
    );
  });

  it("never matches a phrase across two transcripts", () => {
    const turns = [side("host:a:7", 0, "one"), side("guest:b:0", 1, "thanks")];
    expect(findMatches(turns, "one thanks", false)).toEqual([]);
    const sources = [side("host:a:7", 0, "one"), side("host:b:0", 1, "thanks")];
    expect(findMatches(sources, "one thanks", false)).toEqual([]);
    const same = [side("host:a:7", 0, "one"), side("host:a:8", 1, "thanks")];
    expect(findMatches(same, "one thanks", false)).toEqual([
      { indices: [0, 1] },
    ]);
  });

  describe("a phrase another transcript interrupts", () => {
    const abaTurns = [
      side("host:a:0", 0, "one"),
      side("guest:b:0", 1, "yes"),
      side("host:a:1", 2, "thanks"),
    ];

    it("finds A, B, A as the hit of A's own words", () => {
      expect(findMatches(abaTurns, "one thanks", false)).toEqual([
        { indices: [0, 2] },
      ]);
    });

    it("does not find a phrase through the interrupting word", () => {
      expect(findMatches(abaTurns, "one yes", false)).toEqual([]);
      expect(findMatches(abaTurns, "yes", false)).toEqual([{ indices: [1] }]);
    });

    it("finds each interrupted phrase of A, B, A, B, A, B, A in order", () => {
      const turns = [
        side("host:a:0", 0, "one"),
        side("guest:b:0", 1, "x"),
        side("host:a:1", 2, "thanks"),
        side("guest:b:1", 3, "x"),
        side("host:a:2", 4, "one"),
        side("guest:b:2", 5, "x"),
        side("host:a:3", 6, "thanks"),
      ];
      expect(findMatches(turns, "one thanks", false)).toEqual([
        { indices: [0, 2] },
        { indices: [4, 6] },
      ]);
    });

    it("finds a phrase in each of two interleaved transcripts", () => {
      const turns = [
        side("host:a:0", 0, "one"),
        side("guest:b:0", 1, "one"),
        side("host:a:1", 2, "thanks"),
        side("guest:b:1", 3, "thanks"),
      ];
      expect(findMatches(turns, "one thanks", false)).toEqual([
        { indices: [0, 2] },
        { indices: [1, 3] },
      ]);
    });

    it("breaks a phrase on its own transcript's muted word, not on another's", () => {
      const muted: NonNullable<ScriptWord["mark"]> = { kind: "muted" };
      expect(
        findMatches(
          [
            side("host:a:0", 0, "one"),
            side("guest:b:0", 1, "x"),
            side("host:a:1", 2, "thanks", muted),
            side("host:a:2", 3, "thanks"),
          ],
          "one thanks",
          false,
        ),
      ).toEqual([]);
      expect(
        findMatches(
          [
            side("host:a:0", 0, "one"),
            side("guest:b:0", 1, "x", muted),
            side("host:a:1", 2, "thanks"),
          ],
          "one thanks",
          false,
        ),
      ).toEqual([{ indices: [0, 2] }]);
    });

    it("replaces an interrupted hit by its own words only", () => {
      const hit: FindHit[] = [{ indices: [0, 2] }];
      expect(
        replacementChanges(abaTurns, hit, "one thanks", "one thanks"),
      ).toEqual([]);
      expect(
        replacementChanges(abaTurns, hit, "one thanks", "two thanks"),
      ).toEqual([{ indices: [0, 2] }]);
    });
  });

  it("matches case only when asked", () => {
    expect(findMatches(SCRIPT_TURNS, "WELCOME", false)).toEqual([
      { indices: [0] },
    ]);
    expect(findMatches(SCRIPT_TURNS, "WELCOME", true)).toEqual([]);
    expect(findMatches(SCRIPT_TURNS, "Welcome", true)).toEqual([
      { indices: [0] },
    ]);
  });

  it("finds nothing for an empty or blank query", () => {
    expect(findMatches(SCRIPT_TURNS, "", false)).toEqual([]);
    expect(findMatches(SCRIPT_TURNS, "   ", false)).toEqual([]);
  });

  it("ignores spaces around the query and between its words", () => {
    expect(findMatches(SCRIPT_TURNS, "  small   room ", false)).toEqual([
      { indices: [12, 13] },
    ]);
  });

  it("folds each word on its own so a fold that changes the length cannot move a hit", () => {
    const turn: ScriptTurn = {
      ...first(SCRIPT_TURNS),
      words: [
        { index: 0, text: "\u0130" },
        { index: 1, text: "\u0130" },
        { index: 2, text: "a" },
        { index: 3, text: "b" },
        { index: 4, text: "Stra\u00dfe" },
      ],
    };
    expect(findMatches([turn], "a", false)).toEqual([{ indices: [2] }]);
    expect(findMatches([turn], "a b", false)).toEqual([{ indices: [2, 3] }]);
    expect(findMatches([turn], "STRASSE", false)).toEqual([{ indices: [4] }]);
    expect(findMatches([turn], "STRASSE", true)).toEqual([]);
    expect(findMatches([turn], "\u0130", false)).toEqual([
      { indices: [0] },
      { indices: [1] },
    ]);
  });

  it("skips muted words and breaks phrases on them while matching across applied cuts", () => {
    const turn: ScriptTurn = {
      ...first(SCRIPT_TURNS),
      words: [
        { index: 0, text: "one" },
        { index: 1, text: "uh", mark: { kind: "cut", id: "c1", seconds: 0.4 } },
        { index: 2, text: "two" },
        { index: 3, text: "um", mark: { kind: "muted" } },
        { index: 4, text: "um" },
        { index: 5, text: "so" },
        {
          index: 6,
          text: "um",
          mark: { kind: "suggested", id: "s1" },
          muted: true,
        },
        { index: 7, text: "there" },
        { index: 8, text: "so" },
        { index: 9, text: "um", mark: { kind: "suggested", id: "s2" } },
      ],
    };
    expect(findMatches([turn], "one two", false)).toEqual([
      { indices: [0, 2] },
    ]);
    expect(findMatches([turn], "uh", false)).toEqual([]);
    expect(findMatches([turn], "one uh", false)).toEqual([]);
    expect(findMatches([turn], "um", false)).toEqual([
      { indices: [4] },
      { indices: [9] },
    ]);
    expect(findMatches([turn], "so um", false)).toEqual([{ indices: [8, 9] }]);
    expect(findMatches([turn], "so there", false)).toEqual([]);
  });

  it("ignores duplicate copies of a word straddling two utterances", () => {
    const turns = [
      side("host:a:0", 0, "hello"),
      side("host:a:1", 1, "there"),
      side("host:a:1~2", 2, "there"),
      side("host:a:2", 3, "friend"),
    ];
    expect(findMatches(turns, "there", false)).toEqual([{ indices: [1] }]);
    expect(findMatches(turns, "there there", false)).toEqual([]);
    expect(findMatches(turns, "hello there friend", false)).toEqual([
      { indices: [0, 1, 3] },
    ]);
  });

  it("finds hits on a long turn in well under a second", () => {
    const words = Array.from({ length: 50_000 }, (_, index) => ({
      index,
      text: "a",
    }));
    const turn: ScriptTurn = { ...first(SCRIPT_TURNS), words };
    const before = performance.now();
    const spans = findMatches([turn], "a", false);
    expect(spans).toHaveLength(50_000);
    expect(performance.now() - before).toBeLessThan(2000);
  });
});

describe("findMatches for a language without spaces", () => {
  const turn = (texts: string[]): ScriptTurn => ({
    ...first(SCRIPT_TURNS),
    words: texts.map((text, index) => ({ index, text })),
  });
  const found = (texts: string[], query: string) =>
    findMatches([turn(texts)], query, false).map((hit) => hit.indices);

  it("finds a run of whole words, whatever the spaces in the query", () => {
    const texts = ["播", "客", "剪辑", "播客", "播客剪辑"];
    expect(found(texts, "播客")).toEqual([[0, 1], [3]]);
    expect(found(texts, "播 客")).toEqual([[0, 1], [3]]);
    expect(found(texts, "播客剪辑")).toEqual([[0, 1, 2], [4]]);
    expect(found(["สวัสดี", "ครับ"], "สวัสดีครับ")).toEqual([[0, 1]]);
  });

  it("finds words of two languages side by side", () => {
    expect(found(["用", "iPhone", "拍"], "用 iphone 拍")).toEqual([[0, 1, 2]]);
  });

  it("does not match part of a word", () => {
    expect(found(["播客", "剪辑"], "客剪辑")).toEqual([]);
    expect(found(["播客", "剪辑"], "播客剪")).toEqual([]);
    expect(found(["播客"], "播")).toEqual([]);
  });

  it("ignores the marks at the edges of each word, and a mark on its own", () => {
    expect(found(["《播", "客》。"], "播客！")).toEqual([[0, 1]]);
    expect(found(["你", "好，", "世", "界"], "你好，世界")).toEqual([
      [0, 1, 2, 3],
    ]);
    expect(found(["你", "好"], "，")).toEqual([]);
    expect(found(["，", "播", "，", "客"], "播客")).toEqual([[1, 2, 3]]);
  });

  it("does not overlap hits, and goes on after each one", () => {
    expect(found(["哈", "哈", "哈", "哈", "哈"], "哈哈")).toEqual([
      [0, 1],
      [2, 3],
    ]);
    expect(found(["播", "播", "客"], "播客")).toEqual([[1, 2]]);
  });

  it("breaks on a muted word and between two transcripts", () => {
    const muted = turn(["播", "嗯", "客"]);
    const words = muted.words.map((word) =>
      word.index === 1 ? { ...word, mark: { kind: "muted" as const } } : word,
    );
    expect(findMatches([{ ...muted, words }], "播客", false)).toEqual([]);
    expect(
      findMatches(
        [side("a:s:0", 0, "播"), side("b:s:0", 1, "客")],
        "播客",
        false,
      ),
    ).toEqual([]);
  });

  it("stays fast when every word starts a hit that fails", () => {
    const texts = Array.from({ length: 50_000 }, () => "哈");
    const before = performance.now();
    expect(found(texts, `${"哈".repeat(40)}啊`)).toEqual([]);
    expect(performance.now() - before).toBeLessThan(2000);
  });
});

describe("findMatches over turns it has searched before", () => {
  const queries = ["room", "Room", "the", "small room", "so um", "one. Thanks"];

  it("gives the hits a fresh copy of the turns gives, in both case modes", () => {
    const turns = [...SCRIPT_TURNS];
    for (const caseSensitive of [false, true, false]) {
      for (const query of queries) {
        expect(findMatches(turns, query, caseSensitive)).toEqual(
          findMatches([...SCRIPT_TURNS], query, caseSensitive),
        );
      }
    }
  });

  it("searches the new text of a new turns array", () => {
    const before = [side("host:a:0", 0, "one")];
    expect(findMatches(before, "one", false)).toEqual([{ indices: [0] }]);
    const after = [side("host:a:0", 0, "two")];
    expect(findMatches(after, "one", false)).toEqual([]);
    expect(findMatches(after, "two", false)).toEqual([{ indices: [0] }]);
  });
});

describe("findCountText", () => {
  it("counts from one, says when nothing matches and stays silent for no query", () => {
    expect(findCountText("room", 12, 2)).toBe("3 of 12");
    expect(findCountText("room", 1, 0)).toBe("1 of 1");
    expect(findCountText("zzz", 0, -1)).toBe("No matches");
    expect(findCountText("room", 12, -1)).toBe("12 matches");
    expect(findCountText("room", 1, -1)).toBe("1 match");
    expect(findCountText("room", 3, 3)).toBe("3 matches");
    expect(findCountText("  ", 0, -1)).toBe("");
    expect(findCountText("", 5, 0)).toBe("");
  });
});

describe("replacementOk", () => {
  it("wants a token with a letter or a number, like the backend", () => {
    expect(replacementOk("space")).toBe(true);
    expect(replacementOk("a 2")).toBe(true);
    expect(replacementOk("")).toBe(false);
    expect(replacementOk("   ")).toBe(false);
    expect(replacementOk("...")).toBe(false);
    expect(replacementOk("ok ...")).toBe(false);
  });
});

describe("replacementChanges", () => {
  const turn = (texts: string[]): ScriptTurn => ({
    ...first(SCRIPT_TURNS),
    words: texts.map((text, index) => ({ index, text })),
  });
  const hits = (turns: ScriptTurn[], query: string, matchCase = false) =>
    findMatches(turns, query, matchCase);

  it("drops a hit whose replacement is the very words already there", () => {
    const turns = [turn(["Room", "room.", "ROOM", "a", "room,"])];
    const all = hits(turns, "room");
    expect(all).toEqual([
      { indices: [0] },
      { indices: [1] },
      { indices: [2] },
      { indices: [4] },
    ]);
    expect(replacementChanges(turns, all, "room", "Room")).toEqual([
      { indices: [1] },
      { indices: [2] },
      { indices: [4] },
    ]);
    expect(replacementChanges(turns, all, "room", "room")).toEqual([
      { indices: [0] },
      { indices: [2] },
    ]);
    expect(replacementChanges(turns, all, "room", "space")).toEqual(all);
  });

  it("keeps the old edge punctuation unless the replacement brings its own", () => {
    const turns = [turn(["(room),", "x"])];
    const all = hits(turns, "room");
    expect(replacementChanges(turns, all, "room", "room")).toEqual([]);
    expect(replacementChanges(turns, all, "room", "room.")).toEqual(all);
    expect(replacementChanges(turns, all, "room", "(room)")).toEqual(all);
    expect(replacementChanges(turns, all, "room", "room,")).toEqual(all);
  });

  it("compares phrases word by word, and a different number of words is a change", () => {
    const turns = [turn(["small", "room", "Small", "room."])];
    const all = hits(turns, "small room");
    expect(all).toEqual([{ indices: [0, 1] }, { indices: [2, 3] }]);
    expect(replacementChanges(turns, all, "small room", "small room")).toEqual([
      { indices: [2, 3] },
    ]);
    expect(replacementChanges(turns, all, "small room", "Small room")).toEqual([
      { indices: [0, 1] },
    ]);
    expect(replacementChanges(turns, all, "small room", "small")).toEqual(all);
  });

  it("reads a Chinese replacement without spaces as one word", () => {
    const turns = [turn(["播", "客，", "播客"])];
    const all = hits(turns, "播客");
    expect(all).toEqual([{ indices: [0, 1] }, { indices: [2] }]);
    expect(replacementChanges(turns, all, "播客", "博客")).toEqual(all);
    expect(replacementChanges(turns, all, "播客", "播客")).toEqual([
      { indices: [0, 1] },
    ]);
    expect(replacementChanges(turns, all, "播客", "播 客")).toEqual([
      { indices: [2] },
    ]);
  });

  it("changes nothing when the backend would refuse the replacement", () => {
    const turns = [turn(["room"])];
    const all = hits(turns, "room");
    expect(replacementChanges(turns, all, "room", "")).toEqual([]);
    expect(replacementChanges(turns, all, "room", "...")).toEqual([]);
  });

  it.each([
    ["Dr.", "Dr.", "Doctor.", true],
    ["Dr.", "Dr.", "Dr", true],
    ["(Dr.)", "Dr.", "Dr", true],
    ["Dr,", "Dr.", "Dr", false],
    ["50%,", "50%", "50", true],
    ["50,", "50%", "50", false],
    ["Jonn's", "jonn", "Jonn", false],
    ["Jonn\u2019s,", "jonn", "Jonn", false],
    ["Jonn's", "Jonn", "Jonn's", false],
    ["Jonn's", "Jonn's", "Jonn", true],
    ["Acme's", "Acme", "Acme Inc.", true],
    ["Dr. Smith's", "Dr. Smith", "Dr. Smith", false],
    ["Dr. Smith's", "Dr. Smith", "Dr Smith", true],
  ])(
    "says whether %s changes when %s becomes %s",
    (said, query, made, changes) => {
      const turns = [turn(said.split(" "))];
      const all = hits(turns, query);
      expect(all).toHaveLength(1);
      expect(replacementChanges(turns, all, query, made)).toEqual(
        changes ? all : [],
      );
    },
  );
});

describe("per-turn WeakMap cache and replacementChanges lookup parity", () => {
  it("reflects 1-turn edits, turn insertions/deletions, and cross-turn ~2 deduplication", () => {
    const t0: ScriptTurn = {
      ...first(SCRIPT_TURNS),
      id: "t0",
      words: [
        { index: 0, key: "host:a:0", text: "Hello" },
        { index: 1, key: "host:a:1", text: "room" },
      ],
    };
    const t1: ScriptTurn = {
      ...first(SCRIPT_TURNS),
      id: "t1",
      words: [
        { index: 2, key: "host:a:1~2", text: "room" },
        { index: 3, key: "host:a:2", text: "echo" },
      ],
    };
    const t2: ScriptTurn = {
      ...first(SCRIPT_TURNS),
      id: "t2",
      words: [
        { index: 4, key: "host:a:3", text: "Room" },
        { index: 5, key: "host:a:4", text: "end" },
      ],
    };

    const initial = [t0, t1, t2];
    expect(findMatches(initial, "room", false)).toEqual([
      { indices: [1] },
      { indices: [4] },
    ]);
    expect(findMatches(initial, "Room", true)).toEqual([{ indices: [4] }]);

    // Remove t0 (so t1's host:a:1~2 is now the first occurrence) and edit t2
    const editedT2: ScriptTurn = {
      ...t2,
      words: [
        { index: 2, key: "host:a:3", text: "hall" },
        { index: 3, key: "host:a:4", text: "end" },
      ],
    };
    const afterDelete = [
      {
        ...t1,
        words: [
          { index: 0, key: "host:a:1~2", text: "room" },
          { index: 1, key: "host:a:2", text: "echo" },
        ],
      },
      editedT2,
    ];
    expect(findMatches(afterDelete, "room", false)).toEqual([{ indices: [0] }]);
    expect(findMatches(afterDelete, "hall", false)).toEqual([{ indices: [2] }]);

    // Reuse unchanged t0, t1 with an edited t2 in a new turns array
    const editedLast = [
      t0,
      t1,
      {
        ...t2,
        words: [
          { index: 4, key: "host:a:3", text: "studio" },
          { index: 5, key: "host:a:4", text: "end" },
        ],
      },
    ];
    expect(findMatches(editedLast, "room", false)).toEqual([{ indices: [1] }]);
    expect(findMatches(editedLast, "studio", false)).toEqual([
      { indices: [4] },
    ]);
  });

  it("matches replacementChanges across empty hits, gapped indices, and non-monotonic/duplicate fallback", () => {
    const gapped: ScriptTurn[] = [
      { ...first(SCRIPT_TURNS), words: [{ index: 10, text: "Room" }] },
      { ...first(SCRIPT_TURNS), words: [{ index: 25, text: "room" }] },
    ];
    expect(replacementChanges(gapped, [], "room", "hall")).toEqual([]);
    const gappedHits = findMatches(gapped, "room", false);
    expect(replacementChanges(gapped, gappedHits, "room", "room")).toEqual([
      { indices: [10] },
    ]);

    // Non-monotonic & duplicate word indices exercise the Map fallback with last-wins semantics
    const nonMonotonic: ScriptTurn[] = [
      {
        ...first(SCRIPT_TURNS),
        words: [
          { index: 5, text: "Room" },
          { index: 2, text: "room" },
        ],
      },
      {
        ...first(SCRIPT_TURNS),
        words: [{ index: 5, text: "room" }],
      },
    ];
    expect(
      replacementChanges(
        nonMonotonic,
        [{ indices: [5] }, { indices: [2] }],
        "room",
        "room",
      ),
    ).toEqual([]);
    expect(
      replacementChanges(
        nonMonotonic,
        [{ indices: [5] }, { indices: [2] }],
        "room",
        "Room",
      ),
    ).toEqual([{ indices: [5] }, { indices: [2] }]);
  });
});

describe("postings edge cases and randomized reference parity", () => {
  const turnOfWords = (words: ScriptWord[]): ScriptTurn => ({
    ...first(SCRIPT_TURNS),
    words,
  });

  it("enforces greedy non-overlapping matches on repeating multi-word tokens", () => {
    const turns = [
      turnOfWords([
        { index: 0, key: "host:a:0", text: "um" },
        { index: 1, key: "host:a:1", text: "Um," },
        { index: 2, key: "host:a:2", text: "um" },
        { index: 3, key: "host:a:3", text: "um." },
      ]),
    ];
    expect(findMatches(turns, "um um", false)).toEqual([
      { indices: [0, 1] },
      { indices: [2, 3] },
    ]);
    expect(findMatches(turns.slice(0, 1), "um um", true)).toEqual([
      { indices: [2, 3] },
    ]);

    const three = [
      turnOfWords([
        { index: 0, key: "host:a:0", text: "um" },
        { index: 1, key: "host:a:1", text: "um" },
        { index: 2, key: "host:a:2", text: "um" },
      ]),
    ];
    expect(findMatches(three, "um um", false)).toEqual([{ indices: [0, 1] }]);

    const backtrack = [
      turnOfWords([
        { index: 0, key: "host:a:0", text: "a" },
        { index: 1, key: "host:a:1", text: "a" },
        { index: 2, key: "host:a:2", text: "a" },
        { index: 3, key: "host:a:3", text: "b" },
      ]),
    ];
    expect(findMatches(backtrack, "a a b", false)).toEqual([
      { indices: [1, 2, 3] },
    ]);
  });

  it("breaks repeating phrases on muted and punctuation-only words, while skipping cuts", () => {
    const turns = [
      turnOfWords([
        { index: 0, key: "host:a:0", text: "um" },
        { index: 1, key: "host:a:1", text: "um", mark: { kind: "muted" } },
        { index: 2, key: "host:a:2", text: "um" },
        {
          index: 3,
          key: "host:a:3",
          text: "uh",
          mark: { kind: "cut", id: "c1", seconds: 0.2 },
        },
        { index: 4, key: "host:a:4", text: "um" },
        { index: 5, key: "host:a:5", text: "..." },
        { index: 6, key: "host:a:6", text: "um" },
      ]),
    ];
    expect(findMatches(turns, "um um", false)).toEqual([{ indices: [2, 4] }]);
    expect(findMatches(turns, "...", false)).toEqual([]);
    expect(findMatches(turns, "um ...", false)).toEqual([]);
  });

  it("handles Unicode case folding and mode switching on the same turns reference", () => {
    const turns = [
      turnOfWords([
        { index: 0, key: "host:a:0", text: "Straße" },
        { index: 1, key: "host:a:1", text: "STRASSE" },
        { index: 2, key: "host:a:2", text: "λόγος" },
        { index: 3, key: "host:a:3", text: "ΛΌΓΟΣ" },
        { index: 4, text: "unkeyed" },
        { index: 5, text: "word" },
      ]),
    ];
    expect(findMatches(turns, "strasse", false)).toEqual([
      { indices: [0] },
      { indices: [1] },
    ]);
    expect(findMatches(turns, "Straße", true)).toEqual([{ indices: [0] }]);
    expect(findMatches(turns, "STRASSE", true)).toEqual([{ indices: [1] }]);
    expect(findMatches(turns, "ΛΌΓΟΣ", false)).toEqual([
      { indices: [2] },
      { indices: [3] },
    ]);
    expect(findMatches(turns, "λόγος", true)).toEqual([{ indices: [2] }]);
    expect(findMatches(turns, "unkeyed word", false)).toEqual([
      { indices: [4, 5] },
    ]);
  });

  it("matches naive reference across randomized multi-transcript turns and queries", () => {
    const refKey = (text: string, caseSensitive: boolean) => {
      const bare = text
        .normalize("NFC")
        .replace(/^[\p{P}\s]+/u, "")
        .replace(/[\p{P}\s]+$/u, "")
        .replace(/[\u2018\u2019\u02bc]/g, "'");
      return caseSensitive ? bare : bare.toUpperCase().toLowerCase();
    };
    const refFind = (
      turns: readonly ScriptTurn[],
      query: string,
      caseSensitive: boolean,
    ): FindHit[] => {
      const needle = query
        .split(/\s+/)
        .filter((t) => t !== "")
        .map((t) => refKey(t, caseSensitive));
      if (needle.length === 0 || needle.includes("")) return [];
      const groups = new Map<string, { index: number; key: string | null }[]>();
      const seen = new Set<string>();
      for (const turn of turns) {
        for (const w of turn.words) {
          if (w.mark?.kind === "cut") continue;
          if (w.key !== undefined) {
            const lastColon = w.key.lastIndexOf(":");
            const canonical =
              lastColon < 0
                ? w.key
                : `${w.key.slice(0, lastColon + 1)}${w.key.slice(lastColon + 1).replace(/~\d+$/, "")}`;
            if (seen.has(canonical)) continue;
            seen.add(canonical);
          }
          const owner =
            w.key === undefined ? "" : w.key.slice(0, w.key.lastIndexOf(":"));
          const muted = w.mark?.kind === "muted" || w.muted === true;
          const list = groups.get(owner) ?? [];
          list.push({
            index: w.index,
            key: muted ? null : refKey(w.text, caseSensitive),
          });
          groups.set(owner, list);
        }
      }
      const hits: FindHit[] = [];
      for (const group of groups.values()) {
        let at = 0;
        while (at < group.length) {
          const ok =
            at + needle.length <= group.length &&
            needle.every((tok, j) => {
              const key = group[at + j]?.key;
              const last = j === needle.length - 1 && !/'s$/i.test(tok);
              return (last ? key?.replace(/(.)'s$/i, "$1") : key) === tok;
            });
          if (ok) {
            const indices = group
              .slice(at, at + needle.length)
              .map((w) => w.index) as [number, ...number[]];
            hits.push({ indices });
            at += needle.length;
          } else {
            at += 1;
          }
        }
      }
      return hits.sort((a, b) => a.indices[0] - b.indices[0]);
    };

    let seed = 0x12345678;
    const rand = (n: number) => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed % n;
    };
    const pool = [
      "um",
      "Um,",
      "UM!",
      "um",
      "(room)",
      "Room.",
      "don't",
      "don\u2019t",
      "Stra\u00dfe",
      "STRASSE",
      "\u03bb\u03cc\u03b3\u03bf\u03c2",
      "...",
      "a",
      "b",
      "UM's",
      "room\u2019s,",
    ];
    const owners = ["host:a", "guest:b", undefined];
    for (let trial = 0; trial < 25; trial++) {
      const turns: ScriptTurn[] = [];
      let idx = 0;
      const counters = [0, 0, 0];
      for (let t = 0; t < 18; t++) {
        const words: ScriptWord[] = [];
        const len = 1 + rand(6);
        for (let w = 0; w < len; w++) {
          const ownerIdx = rand(owners.length);
          const owner = owners[ownerIdx];
          const repeat =
            owner !== undefined &&
            w === 0 &&
            counters[ownerIdx]! > 0 &&
            rand(5) === 0;
          const wi = repeat ? counters[ownerIdx]! - 1 : counters[ownerIdx]!++;
          const key =
            owner === undefined
              ? undefined
              : `${owner}:${wi}${repeat ? "~2" : ""}`;
          const roll = rand(10);
          const mark: ScriptWord["mark"] | undefined =
            roll === 0
              ? { kind: "cut", id: `c${idx}`, seconds: 0.1 }
              : roll === 1
                ? { kind: "muted" }
                : undefined;
          words.push({
            index: idx++,
            ...(key ? { key } : {}),
            text: pool[rand(pool.length)]!,
            ...(mark ? { mark } : {}),
            ...(roll === 2 ? { muted: true } : {}),
          });
        }
        turns.push({ ...first(SCRIPT_TURNS), id: `t${t}`, words });
      }
      const queries = [
        "um",
        "um um",
        "um um um",
        "Room",
        "don't",
        "strasse",
        "\u039b\u038c\u0393\u039f\u03a3",
        "um room",
        "um's",
        "...",
      ];
      for (const caseSensitive of [false, true, false]) {
        for (const q of queries) {
          const expected = refFind(turns, q, caseSensitive);
          const actual = findMatches(turns, q, caseSensitive);
          expect(actual).toEqual(expected);
          if (actual.length > 0) {
            expect(replacementChanges(turns, actual, q, "Room")).toEqual(
              replacementChanges([...turns], expected, q, "Room"),
            );
            expect(replacementChanges(turns, actual, q, "um room")).toEqual(
              replacementChanges([...turns], expected, q, "um room"),
            );
          }
        }
      }
    }
  });
});

import { describe, expect, it, vi } from "vitest";
import { pendingEditView } from "../../../test/fixtures";
import type {
  CombinedUtterance,
  PendingEditView,
  TranscriptWordView,
} from "../../../types/project";
import { scriptModelForInputs } from "./scriptHostModel";
import * as scriptModel from "./scriptModel";

const { buildScriptBase, buildScriptModel, withSuggestions } = scriptModel;
const person = (name: string) => ({ name, colorIndex: 0 });

const word = (
  index: number,
  start: number,
  extra: Partial<TranscriptWordView> = {},
): TranscriptWordView => ({
  text: `w${index}`,
  word_index: index,
  start,
  end: start + 0.5,
  timeline_start: start,
  timeline_end: start + 0.5,
  mappable: true,
  ...extra,
});

const row = (
  track: string,
  words: TranscriptWordView[],
  source: string | null = null,
): CombinedUtterance => ({
  track_id: track,
  source_id: source,
  speaker: track,
  start: words[0]?.start ?? 0,
  end: words.at(-1)?.end ?? 0,
  text: words.map((w) => w.text).join(" "),
  mappable: true,
  words,
});

const cut = (
  id: string,
  from: number | null,
  to: number | null,
  extra: Partial<PendingEditView> = {},
) =>
  pendingEditView({
    id,
    type: "cut",
    track_id: "host",
    applied: false,
    source_start: from,
    source_end: to,
    track_ids: [extra.track_id ?? "host"],
    ...extra,
  });

const boundary = {
  id: "eb",
  track_id: "host",
  left_clip_id: "l",
  right_clip_id: "r",
  timeline_join_sec: 2,
  cutaway_source_start: 2,
  cutaway_source_end: 3,
  has_cutaway: true,
  cutaway_word_ids: [
    {
      track_id: "host",
      source_id: null,
      word_index: 2,
      text: "w2",
      start: 2,
      end: 2.5,
    },
  ],
};

const utterances = [
  row("host", [
    word(0, 0),
    word(1, 1, { ignored: true }),
    word(2, 2, { mappable: false, timeline_start: null, timeline_end: null }),
    word(3, 3),
  ]),
  row("guest", [word(0, 1), word(1, 2)]),
  row("host", [word(0, 0.5), word(1, 1)], "take-2"),
];
const base = () =>
  buildScriptBase({ utterances, boundaries: [boundary], person });

const marked = (pending: PendingEditView[]) =>
  withSuggestions(base(), pending)
    .turns.flatMap((t) => t.words)
    .flatMap((w) =>
      w.mark?.kind === "suggested" ? [`${w.key}=${w.mark.id}`] : [],
    );

describe("withSuggestions", () => {
  it("lets the first cut in the list mark a word two cuts cover", () => {
    expect(marked([cut("b", 2.9, 9), cut("a", 0, 9)])).toEqual([
      "host::0=a",
      "host::1=a",
      "host::3=b",
      "host:take-2:0=a",
      "host:take-2:1=a",
    ]);
  });

  it("covers a word whose middle is exactly on either edge", () => {
    expect(marked([cut("a", 3.25, 4)])).toEqual(["host::3=a"]);
    expect(marked([cut("a", 2.9, 3.25)])).toEqual(["host::3=a"]);
    expect(marked([cut("a", 3.26, 4)])).toEqual([]);
  });

  it("marks every track the cut names and never a cut preview", () => {
    expect(
      marked([cut("a", 2, 2.6, { track_ids: ["host", "guest"] })]),
    ).toEqual(["guest::1=a"]);
  });

  it("skips applied, unbounded, reversed and non-cut suggestions", () => {
    expect(
      marked([
        cut("a", 0, 9, { applied: true }),
        cut("b", null, 9),
        cut("c", 9, 0),
        cut("d", 0, 9, { type: "set_envelope" }),
      ]),
    ).toEqual([]);
  });

  it("keeps an ignored word muted under its suggestion", () => {
    const words = withSuggestions(base(), [cut("a", 1, 1.6)]).turns[0]?.words;
    expect(words?.find((w) => w.key === "host::1")).toMatchObject({
      muted: true,
      mark: { kind: "suggested", id: "a" },
    });
  });

  it("keeps marking when one word has no usable source time", () => {
    const rows = [
      row("host", [word(0, 5), word(1, Number.NaN), word(2, 1), word(3, 3)]),
    ];
    const model = buildScriptModel({
      utterances: rows,
      boundaries: [],
      pending: [cut("a", 0, 4)],
      person,
    });
    expect(model.turns[0]?.words.map((w) => w.mark?.kind)).toEqual([
      undefined,
      undefined,
      "suggested",
      "suggested",
    ]);
  });

  it("copies only the turns it marks and leaves the base alone", () => {
    const shared = base();
    const before = structuredClone(shared.turns);
    const layered = withSuggestions(shared, [cut("a", 3, 4)]);
    expect(layered.turns[0]).not.toBe(shared.turns[0]);
    expect(layered.turns[1]).toBe(shared.turns[1]);
    expect(layered.refs).toBe(shared.refs);
    expect(shared.turns).toEqual(before);
    expect(withSuggestions(shared, []).turns).toBe(shared.turns);
  });

  it("matches a word-by-word scan on seeded transcripts", () => {
    let seed = 7;
    const r = () => {
      seed = (seed * 48271) % 2147483647;
      return seed / 2147483647;
    };
    let compared = 0;
    for (let run = 0; run < 40; run++) {
      const rows = Array.from({ length: 12 }, (_, u) =>
        row(
          r() < 0.5 ? "host" : "guest",
          Array.from({ length: 6 }, (_, i) =>
            word(u * 6 + i, Math.floor(r() * 80) / 2, { ignored: r() < 0.1 }),
          ),
          r() < 0.2 ? "take-2" : null,
        ),
      );
      const pending = Array.from({ length: 15 }, (_, i) => {
        const from = Math.floor(r() * 160) / 4;
        return cut(`p${i}`, from, from + r() * 5 - 0.5, {
          track_id: r() < 0.5 ? "host" : "guest",
          applied: r() < 0.1,
          ...(r() < 0.3 ? { track_ids: ["host", "guest"] } : {}),
        });
      });
      const input = { utterances: rows, boundaries: [], person };
      const plain = buildScriptModel({ ...input, pending: [] });
      const model = buildScriptModel({ ...input, pending });
      const spoken = rows.flatMap((u) =>
        (u.words ?? []).map((w) => ({ track: u.track_id, w })),
      );
      const expected = plain.turns.map((turn) => ({
        ...turn,
        words: turn.words.map((shown) => {
          const { track, w } = spoken[shown.index]!;
          const mid = (w.start + w.end) / 2;
          const hit = pending.find(
            (p) =>
              !p.applied &&
              p.track_ids?.includes(track) &&
              mid >= p.source_start! &&
              mid <= p.source_end!,
          );
          if (hit) compared += 1;
          return hit
            ? { ...shown, mark: { kind: "suggested", id: hit.id } }
            : shown;
        }),
      }));
      expect(model.turns).toEqual(expected);
      expect(model.refs).toEqual(plain.refs);
    }
    expect(compared).toBeGreaterThan(100);
  });
});

describe("scriptModelForInputs", () => {
  it("builds the transcript again for new cuts but not for new suggestions", () => {
    const spy = vi.spyOn(scriptModel, "buildScriptBase");
    try {
      const source = {
        utterances: [...utterances],
        boundaries: [boundary],
        pending: [cut("a", 3, 4)],
        tracks: [],
      };
      const first = scriptModelForInputs(source);
      const next = scriptModelForInputs({ ...source, pending: [] });
      expect(spy).toHaveBeenCalledTimes(1);
      expect(next.texts).toBe(first.texts);
      expect(next.model.turns[1]).toBe(first.model.turns[1]);
      expect(scriptModelForInputs(source)).toBe(first);
      scriptModelForInputs({ ...source, boundaries: [] });
      expect(spy).toHaveBeenCalledTimes(2);
    } finally {
      spy.mockRestore();
    }
  });
});

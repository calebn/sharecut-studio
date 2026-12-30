import { describe, expect, it } from "vitest";
import type { ScriptModel } from "./scriptModel";
import { playIndexOf, playKeyAt, wordAt } from "./useScriptPlayback";

function makeModel(
  turns: Array<
    Array<{
      index: number;
      start: number;
      end: number;
      muted?: boolean;
    }>
  >,
): ScriptModel {
  const times = new Map<number, { start: number; end: number }>();
  const scriptTurns = turns.map((words, tIdx) => ({
    id: `t${tIdx}`,
    speakerId: "host",
    speaker: { name: "Host", colorIndex: 0 },
    time: "0:00",
    words: words.map((w) => {
      times.set(w.index, { start: w.start, end: w.end });
      return {
        index: w.index,
        text: `w${w.index}`,
        ...(w.muted ? { mark: { kind: "muted" as const } } : {}),
      };
    }),
  }));
  return {
    turns: scriptTurns,
    refs: [],
    indexOf: () => undefined,
    seekSecOf: (i) => times.get(i)?.start ?? null,
    timeOf: (i) => times.get(i) ?? null,
    isCut: () => false,
    starts: [],
  };
}

function referencePlayIndex(model: ScriptModel, silent: ReadonlySet<number>) {
  const entries: Array<{ index: number; start: number; end: number }> = [];
  for (const turn of model.turns) {
    for (const word of turn.words) {
      if (silent.has(word.index) || word.mark?.kind === "muted") continue;
      const time = model.timeOf(word.index);
      if (time) entries.push({ index: word.index, ...time });
    }
  }
  entries.sort((a, b) => a.start - b.start || a.index - b.index);
  const reach: number[] = [];
  let latest = Number.NEGATIVE_INFINITY;
  for (const entry of entries) {
    latest = Math.max(latest, entry.end);
    reach.push(latest);
  }
  return { entries, reach };
}

describe("playIndexOf monotonic fast-path and unsorted parity", () => {
  it("matches sorted reference on strictly monotonic turns", () => {
    const model = makeModel([
      [
        { index: 0, start: 1, end: 1.4 },
        { index: 1, start: 1.5, end: 2.0 },
        { index: 2, start: 2.0, end: 2.5, muted: true },
      ],
      [
        { index: 3, start: 3.0, end: 3.5 },
        { index: 4, start: 3.5, end: 4.0 },
      ],
    ]);
    const silent = new Set([1]);
    const got = playIndexOf(model, silent);
    const expected = referencePlayIndex(model, silent);
    expect(got).toEqual(expected);
    for (const sec of [0, 1, 1.2, 1.7, 3.0, 3.7, 5]) {
      expect(playKeyAt(got, sec)).toBe(playKeyAt(expected, sec));
      expect(wordAt(got, sec)).toBe(wordAt(expected, sec));
    }
  });

  it("matches sorted reference on unsorted, overlapping, and equal-start words", () => {
    const model = makeModel([
      [
        { index: 0, start: 10, end: 13 },
        { index: 1, start: 14, end: 14.5 },
      ],
      [
        { index: 2, start: 12, end: 12.6 },
        { index: 3, start: 12, end: 12.3 },
        { index: 4, start: 10, end: 10.4 },
      ],
    ]);
    const silent = new Set<number>();
    const got = playIndexOf(model, silent);
    const expected = referencePlayIndex(model, silent);
    expect(got).toEqual(expected);
    for (const sec of [9, 10, 10.2, 12, 12.2, 12.5, 13, 14.2, 15]) {
      expect(playKeyAt(got, sec)).toBe(playKeyAt(expected, sec));
      expect(wordAt(got, sec)).toBe(wordAt(expected, sec));
    }
  });

  it("handles empty models cleanly", () => {
    const model = makeModel([]);
    const got = playIndexOf(model, new Set());
    expect(got).toEqual({ entries: [], reach: [] });
    expect(playKeyAt(got, 0)).toBe("|");
    expect(wordAt(got, 0)).toBeUndefined();
  });
});

import { describe, expect, it } from "vitest";
import { type PersonData } from "./personData";
import {
  pieceRange,
  piecesOf,
  type ScriptStop,
  stopContaining,
} from "./scriptPieces";
import { selectionSummary, selectionSummaryInTurns } from "./scriptSelection";

const HOST_PERSON: PersonData = { name: "Host", colorIndex: 0 };
const GUEST_PERSON: PersonData = { name: "Guest", colorIndex: 1 };

describe("scriptPieces & scriptSelection Round 10 perf parity", () => {
  it("resolves stopContaining identically via binary search across disjoint and overlapping stops", () => {
    const disjoint: ScriptStop[] = Array.from({ length: 400 }, (_, i) => ({
      kind: i % 10 === 5 ? "cut" : "word",
      start: i * 3,
      end: i * 3 + (i % 10 === 5 ? 1 : 0),
    }));
    for (let probe = 0; probe < 1205; probe += 1) {
      const expected = disjoint.find(
        (stop) => stop.start <= probe && probe <= stop.end,
      );
      expect(stopContaining(disjoint, probe)).toBe(expected);
    }

    const overlapping: ScriptStop[] = [
      { kind: "word", start: 0, end: 2 },
      { kind: "word", start: 2, end: 4 },
    ];
    expect(stopContaining(overlapping, 2)).toBe(overlapping[0]);
    expect(stopContaining(disjoint, undefined)).toBeUndefined();
  });

  it("matches selectionSummary(piecesByTurn.flat()) bit-for-bit across all selection kinds on 150 turns", () => {
    let idx = 0;
    const turns = Array.from({ length: 150 }, (_, t) => {
      const words = Array.from({ length: 12 }, (__, w) => {
        const index = idx++;
        const kind =
          t === 40 && w >= 2 && w <= 4
            ? { kind: "cut" as const, id: "cut-40", seconds: 1.5 }
            : t === 60 && w === 3
              ? {
                  kind: "cut" as const,
                  id: "cut-60-seam",
                  seconds: 0.4,
                  seamOnly: true as const,
                }
              : t === 80 && w >= 4 && w <= 6
                ? { kind: "suggested" as const, id: "sug-80" }
                : t === 90 && w >= 1 && w <= 2
                  ? { kind: "muted" as const }
                  : undefined;
        return {
          index,
          key: `t:s:${index}`,
          text: `word${index}`,
          ...(kind ? { mark: kind } : {}),
        };
      });
      return {
        id: `turn-${t}`,
        speakerId: t % 2 === 0 ? "host" : "guest",
        speaker: t % 2 === 0 ? HOST_PERSON : GUEST_PERSON,
        time: `${t}:00`,
        words,
      };
    });

    const piecesByTurn = turns.map((t) => piecesOf(t.words, false));
    const ranges = piecesByTurn.map(pieceRange);
    const flat = piecesByTurn.flat();

    const selections = [
      null,
      { kind: "cut" as const, id: "cut-40" },
      { kind: "cut" as const, id: "missing" },
      { kind: "suggestion" as const, id: "sug-80" },
      { kind: "suggestion" as const, id: "missing" },
      { kind: "words" as const, anchor: 50, head: 50 },
      { kind: "words" as const, anchor: 482, head: 1085 },
      { kind: "words" as const, anchor: 723, head: 725 },
    ];
    for (const sel of selections) {
      expect(selectionSummaryInTurns(piecesByTurn, ranges, sel)).toBe(
        selectionSummary(flat, sel),
      );
    }
  });
});

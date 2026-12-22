import { describe, expect, it } from "vitest";
import { EarlySignals } from "./earlySignals";
import type { RecordSignal } from "./signalBus";

const signal = (from: string, candidate: string): RecordSignal => ({
  type: "Signal",
  from,
  to: "me",
  candidate: { candidate },
});

describe("EarlySignals", () => {
  it("keeps the newest signals per peer and hands them over once", () => {
    const early = new EarlySignals(2);
    for (const c of ["1", "2", "3"]) early.hold(signal("a", c));
    early.hold(signal("b", "4"));
    expect(early.take("a").map((m) => m.candidate?.candidate)).toEqual([
      "2",
      "3",
    ]);
    expect(early.take("a")).toEqual([]);
    early.drop("b");
    expect(early.take("b")).toEqual([]);
  });
});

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

  it("keeps the offer when more candidates come than it holds", () => {
    const early = new EarlySignals(3);
    early.hold({
      type: "Signal",
      from: "a",
      to: "me",
      description: { type: "offer", sdp: "offer" },
    });
    for (const c of ["1", "2", "3"]) early.hold(signal("a", c));
    expect(
      early.take("a").map((m) => m.description?.sdp ?? m.candidate?.candidate),
    ).toEqual(["offer", "2", "3"]);
  });

  it("drops what it held from a peer once that peer sends a newer offer", () => {
    const early = new EarlySignals(4);
    early.hold(signal("a", "old"));
    early.hold({
      type: "Signal",
      from: "a",
      to: "me",
      description: { type: "offer", sdp: "new" },
    });
    early.hold(signal("a", "new"));
    expect(early.take("a").map((m) => m.description?.sdp ?? "c")).toEqual([
      "new",
      "c",
    ]);
  });
});

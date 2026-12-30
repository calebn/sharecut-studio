import { describe, expect, it } from "vitest";
import { linkHealth, linkTotals } from "./callHealth";

const report = (...stats: Record<string, unknown>[]) =>
  new Map(stats.map((stat) => [stat.id, stat])) as unknown as RTCStatsReport;

const audio = (id: string, over: Record<string, unknown>) => ({
  id,
  type: "inbound-rtp",
  kind: "audio",
  ...over,
});

describe("linkTotals", () => {
  it("reads the pair in use and every audio stream, not the video or muted silence", () => {
    const totals = linkTotals(
      report(
        { id: "t", type: "transport", selectedCandidatePairId: "used" },
        { id: "other", type: "candidate-pair", currentRoundTripTime: 9 },
        { id: "used", type: "candidate-pair", currentRoundTripTime: 0.05 },
        audio("a", {
          packetsLost: 1,
          packetsReceived: 99,
          concealedSamples: 500,
          silentConcealedSamples: 200,
          totalSamplesReceived: 1000,
          jitterBufferDelay: 2,
          jitterBufferEmittedCount: 40,
        }),
        audio("b", { packetsReceived: 1, totalSamplesReceived: 1000 }),
        { id: "v", type: "inbound-rtp", kind: "video", packetsLost: 50 },
      ),
    );
    expect(totals).toEqual({
      rttMs: 50,
      jitterDelaySec: 2,
      jitterEmitted: 40,
      lost: 1,
      received: 100,
      concealed: 300,
      samples: 2000,
    });
  });

  it("falls back to the nominated pair", () => {
    const totals = linkTotals(
      report({
        id: "p",
        type: "candidate-pair",
        nominated: true,
        state: "succeeded",
        currentRoundTripTime: 0.2,
      }),
    );
    expect(totals.rttMs).toBe(200);
  });
});

describe("linkHealth", () => {
  const before = linkTotals(report());

  it("is what happened between two readings", () => {
    const after = {
      rttMs: 30,
      jitterDelaySec: 4,
      jitterEmitted: 100,
      lost: 3,
      received: 97,
      concealed: 20,
      samples: 1000,
    };
    expect(linkHealth("media", before, after)).toEqual({
      id: "media",
      delay_ms: 70,
      lost: 0.03,
      concealed: 0.02,
    });
  });

  it("has no delay when a part of it is missing, also once totals fall", () => {
    const at = (
      rttMs: number | null,
      jitterDelaySec: number,
      jitterEmitted: number,
    ) => ({ ...before, rttMs, jitterDelaySec, jitterEmitted });
    const then = at(20, 13, 100);
    for (const now of [
      at(20, 13, 100), // no sample left the buffer
      at(20, 1, 10), // the connection was built again
      at(20, 12, 150), // a stream left, others went on
      at(null, 26, 200), // no round trip
    ]) {
      expect(linkHealth("media", then, now).delay_ms).toBeNull();
    }
  });

  it("has no delay to report without a round trip or any audio", () => {
    expect(linkHealth("media", before, before)).toEqual({
      id: "media",
      delay_ms: null,
      lost: 0,
      concealed: 0,
    });
  });
});

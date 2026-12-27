import { describe, expect, it } from "vitest";
import {
  askedForMs,
  consentBounds,
  consentLeadMs,
  partialCoverage,
  spansFromMetas,
  spansFromRows,
  takeCoverage,
  takeLengthMs,
} from "./takeCoverage";
import type { RecordSnapshot, TakeState } from "./types";

describe("askedForMs", () => {
  const pause = (at: number, until: number | null) => ({
    seq: 0,
    pause_wall_ms: at,
    resume_wall_ms: until,
  });
  // Started at 1000 on the wall; the recording starts 4 s into the take and is 10 s long.
  const asked = (take: Partial<TakeState>) =>
    askedForMs(
      {
        take_index: 0,
        session_start_wall_ms: 1000,
        session_start_iso: "",
        pauses: [],
        consented_participant_ids: ["p1"],
        ...take,
      },
      "p1",
      4000,
      10_000,
    );
  const window = (end: number | null) => ({
    consent_windows: { p1: [{ start_wall_ms: 1000, end_wall_ms: end }] },
  });

  it.each<[string, Partial<TakeState>, number]>([
    ["all of it while the take goes on", window(null), 10_000],
    ["up to a pause", { pauses: [pause(11_000, null)] }, 6000],
    [
      "up to a pause that is over, when it ended in it",
      { pauses: [pause(11_000, 60_000)] },
      6000,
    ],
    [
      "all of it when it missed a whole pause",
      { pauses: [pause(11_000, 12_000)] },
      10_000,
    ],
    [
      "all of it after an earlier pause",
      { pauses: [pause(3000, 4000)] },
      10_000,
    ],
    [
      "all of it when its clock was read a hair before the pause it followed",
      { pauses: [pause(5000.4, 60_000)] },
      10_000,
    ],
    ["up to Stop", { stopped_wall_ms: 8000 }, 3000],
    [
      "up to the pause that Stop ended",
      { pauses: [pause(11_000, 12_000)], stopped_wall_ms: 12_000 },
      6000,
    ],
    [
      "up to Stop after a missed pause, with the pause in it",
      { pauses: [pause(7000, 9000)], stopped_wall_ms: 11_000 },
      6000,
    ],
    ["up to a Decline or a removal", window(9000), 4000],
    [
      "up to a Decline before the pause",
      { ...window(9000), pauses: [pause(11_000, null)] },
      4000,
    ],
    ["nothing when all of it came after Stop", { stopped_wall_ms: 3000 }, 0],
  ])("is %s", (_name, take, ms) => {
    expect(asked(take)).toBe(ms);
  });
});

describe("takeCoverage", () => {
  it("reads one span from the start to the end as full", () => {
    expect(takeCoverage([{ startMs: 0, durationMs: 60_000 }], 60_000)).toEqual({
      kind: "full",
      takeMs: 60_000,
      keptMs: 60_000,
    });
  });

  it("reports a lead-in gap when the first span starts late", () => {
    expect(
      takeCoverage([{ startMs: 20_000, durationMs: 40_000 }], 60_000),
    ).toEqual({
      kind: "partial",
      takeMs: 60_000,
      keptMs: 40_000,
      gaps: [{ startMs: 0, durationMs: 20_000 }],
    });
  });

  it("reports a seam gap between two spans", () => {
    expect(
      takeCoverage(
        [
          { startMs: 0, durationMs: 30_000 },
          { startMs: 49_000, durationMs: 11_000 },
        ],
        60_000,
      ),
    ).toEqual({
      kind: "partial",
      takeMs: 60_000,
      keptMs: 41_000,
      gaps: [{ startMs: 30_000, durationMs: 19_000 }],
    });
  });

  it("reports a tail gap when the last span ends early", () => {
    expect(takeCoverage([{ startMs: 0, durationMs: 45_000 }], 60_000)).toEqual({
      kind: "partial",
      takeMs: 60_000,
      keptMs: 45_000,
      gaps: [{ startMs: 45_000, durationMs: 15_000 }],
    });
  });

  it("reads seams and edges under 1500 ms as full", () => {
    expect(
      takeCoverage(
        [
          { startMs: 1_000, durationMs: 29_000 },
          { startMs: 30_800, durationMs: 28_500 },
        ],
        60_000,
      ),
    ).toEqual({ kind: "full", takeMs: 60_000, keptMs: 57_500 });
  });

  it("clamps what was kept to the take when the device ran past the stop", () => {
    expect(takeCoverage([{ startMs: 0, durationMs: 61_000 }], 60_000)).toEqual({
      kind: "full",
      takeMs: 60_000,
      keptMs: 60_000,
    });
    expect(
      takeCoverage(
        [
          { startMs: 0, durationMs: 30_000 },
          { startMs: 33_000, durationMs: 30_000 },
        ],
        60_000,
      ),
    ).toEqual({
      kind: "partial",
      takeMs: 60_000,
      keptMs: 57_000,
      gaps: [{ startMs: 30_000, durationMs: 3_000 }],
    });
  });

  it("flags a flapping mic whose 1 s gaps add up to 3 s", () => {
    const spans = [0, 1, 2].map((n) => ({
      startMs: n * 20_000,
      durationMs: 19_000,
    }));
    expect(takeCoverage(spans, 60_000)).toEqual({
      kind: "partial",
      takeMs: 60_000,
      keptMs: 57_000,
      gaps: [
        { startMs: 19_000, durationMs: 1_000 },
        { startMs: 39_000, durationMs: 1_000 },
        { startMs: 59_000, durationMs: 1_000 },
      ],
    });
  });

  it("reads 1 s gaps that add up to under 3 s as full", () => {
    const spans = [0, 1].map((n) => ({
      startMs: n * 20_000,
      durationMs: 19_000,
    }));
    expect(takeCoverage(spans, 40_000)).toEqual({
      kind: "full",
      takeMs: 40_000,
      keptMs: 38_000,
    });
  });

  it("reads no spans, or only empty ones, as none", () => {
    expect(takeCoverage([], 60_000)).toEqual({ kind: "none", takeMs: 60_000 });
    expect(takeCoverage([{ startMs: 0, durationMs: 0 }], 60_000)).toEqual({
      kind: "none",
      takeMs: 60_000,
    });
  });
});

describe("takeCoverage with a late consent", () => {
  it("measures the take from the consent, so the span before it is not missing", () => {
    expect(
      takeCoverage([{ startMs: 20_000, durationMs: 40_000 }], 60_000, 20_000),
    ).toEqual({ kind: "full", takeMs: 40_000, keptMs: 40_000 });
  });

  it("still reports a gap after the consent", () => {
    expect(
      takeCoverage([{ startMs: 30_000, durationMs: 30_000 }], 60_000, 20_000),
    ).toEqual({
      kind: "partial",
      takeMs: 40_000,
      keptMs: 30_000,
      gaps: [{ startMs: 20_000, durationMs: 10_000 }],
    });
  });

  it("starts at the first held span when audio exists before the consent", () => {
    expect(
      takeCoverage([{ startMs: 0, durationMs: 60_000 }], 600_000, 300_000),
    ).toEqual({
      kind: "partial",
      takeMs: 600_000,
      keptMs: 60_000,
      gaps: [{ startMs: 60_000, durationMs: 540_000 }],
    });
  });

  it("starts at the first held span when the lead-in cannot be attributed", () => {
    expect(
      takeCoverage(
        [{ startMs: 300_000, durationMs: 300_000 }],
        600_000,
        Number.POSITIVE_INFINITY,
      ),
    ).toEqual({ kind: "full", takeMs: 300_000, keptMs: 300_000 });
  });

  it("still reads an unattributed take with no audio as none", () => {
    expect(takeCoverage([], 60_000, Number.POSITIVE_INFINITY)).toEqual({
      kind: "none",
      takeMs: 60_000,
    });
  });

  it("adds the lead-in, seams and tail past 3 s as partial even when each is under 1.5 s", () => {
    expect(
      takeCoverage(
        [
          { startMs: 1_400, durationMs: 20_000 },
          { startMs: 22_200, durationMs: 36_900 },
        ],
        60_000,
      ),
    ).toEqual({
      kind: "partial",
      takeMs: 60_000,
      keptMs: 56_900,
      gaps: [
        { startMs: 0, durationMs: 1_400 },
        { startMs: 21_400, durationMs: 800 },
        { startMs: 59_100, durationMs: 900 },
      ],
    });
  });

  it("reads no spans after the consent as none", () => {
    expect(takeCoverage([], 60_000, 20_000)).toEqual({
      kind: "none",
      takeMs: 40_000,
    });
  });
});

describe("consentLeadMs", () => {
  const take = {
    take_index: 0,
    session_start_wall_ms: 1_000,
    stopped_wall_ms: 101_000,
    pauses: [{ seq: 0, pause_wall_ms: 6_000, resume_wall_ms: 16_000 }],
  } as unknown as TakeState;

  it("is the active time from take start to consent, pauses excluded", () => {
    expect(consentLeadMs(take, 31_000)).toBe(20_000);
  });

  it("is zero for a consent before the take", () => {
    expect(consentLeadMs(take, 500)).toBe(0);
  });

  it("cannot be attributed for a consent after the take stopped, which belongs to a later take", () => {
    expect(consentLeadMs(take, 150_000)).toBe(Number.POSITIVE_INFINITY);
  });

  it("cannot be attributed without a consent stamp", () => {
    expect(consentLeadMs(take, null)).toBe(Number.POSITIVE_INFINITY);
    expect(consentLeadMs(take, undefined)).toBe(Number.POSITIVE_INFINITY);
  });

  it("stops counting inside a pause that is still open at consent", () => {
    const open = {
      ...take,
      pauses: [{ seq: 0, pause_wall_ms: 6_000, resume_wall_ms: null }],
    } as unknown as TakeState;
    expect(consentLeadMs(open, 31_000)).toBe(5_000);
  });
});

describe("partialCoverage for the host rows", () => {
  const take = {
    take_index: 0,
    session_start_wall_ms: 0,
    stopped_wall_ms: 600_000,
    pauses: [],
  } as unknown as TakeState;
  const snapshotWith = (consented: number | null) =>
    ({
      take_index: 0,
      state: "stopped",
      participants: [{ participant_id: "g", consented_wall_ms: consented }],
    }) as unknown as RecordSnapshot;
  const rows = [
    {
      take_index: 0,
      segment_index: 0,
      join_offset_ms: 300_000,
      byte_length: 44 + 300_000 * 96,
    },
  ] as never;

  it("reads a late joiner's complete take as full once a later consent re-stamped them or cleared the stamp", () => {
    expect(partialCoverage(rows, take, snapshotWith(710_000), "g")).toBeNull();
    expect(partialCoverage(rows, take, snapshotWith(null), "g")).toBeNull();
  });

  it("still counts the lead-in as missing when the consent predates the take", () => {
    expect(partialCoverage(rows, take, snapshotWith(-5_000), "g")).toEqual({
      keptSec: 300,
      takeSec: 600,
    });
  });
});

describe("spansFromMetas", () => {
  it("turns samples at 48 kHz into milliseconds from the join offset", () => {
    expect(
      spansFromMetas([
        {
          sessionId: "s",
          takeIndex: 0,
          participantId: "p",
          segmentIndex: 0,
          sampleRate: 48_000,
          joinOffsetMs: 2_000,
          samplesWritten: 96_000,
          complete: true,
        },
      ]),
    ).toEqual([{ startMs: 2_000, durationMs: 2_000 }]);
  });
});

describe("spansFromRows", () => {
  it("turns the file size after the 44-byte header into milliseconds", () => {
    expect(
      spansFromRows([
        {
          participant_id: "p",
          take_index: 0,
          segment_index: 0,
          acked_parts: [],
          byte_length: 44 + 96 * 3_000,
          join_offset_ms: 5_000,
        },
      ]),
    ).toEqual([{ startMs: 5_000, durationMs: 3_000 }]);
  });
});

describe("takeLengthMs", () => {
  it("excludes paused time from a stopped take", () => {
    const take = {
      take_index: 0,
      session_start_wall_ms: 1_000,
      stopped_wall_ms: 101_000,
      pauses: [{ seq: 0, pause_wall_ms: 31_000, resume_wall_ms: 51_000 }],
    } as unknown as TakeState;
    const snapshot = { take_index: 1, state: "stopped" } as RecordSnapshot;
    expect(takeLengthMs(take, snapshot)).toBe(80_000);
  });
});

describe("consent windows", () => {
  const take = {
    take_index: 0,
    session_start_wall_ms: 1_000,
    stopped_wall_ms: 601_000,
    pauses: [{ seq: 0, pause_wall_ms: 101_000, resume_wall_ms: 111_000 }],
    consent_windows: {
      g: [
        { start_wall_ms: 1_000, end_wall_ms: 201_000 },
        { start_wall_ms: 301_000, end_wall_ms: null },
      ],
      late: [{ start_wall_ms: 61_000, end_wall_ms: null }],
      left: [{ start_wall_ms: 1_000, end_wall_ms: 501_000 }],
    },
  } as unknown as TakeState;

  it("excuses a decline until the next accept, on the recording clock", () => {
    expect(consentBounds(take, "g", 999_999)).toEqual({
      leadMs: 0,
      declined: [{ startMs: 190_000, durationMs: 100_000 }],
    });
  });

  it("keeps each take's own lead, whatever a later consent stamped", () => {
    expect(consentBounds(take, "late", 999_999)).toEqual({
      leadMs: 60_000,
      declined: [],
    });
  });

  it("excuses a decline that no accept followed until the stop", () => {
    expect(consentBounds(take, "left", null).declined).toEqual([
      { startMs: 490_000, durationMs: 100_000 },
    ]);
  });

  it("falls back to the single consent time for a take stored without windows", () => {
    const legacy = { ...take, consent_windows: undefined } as TakeState;
    expect(consentBounds(legacy, "g", 31_000)).toEqual({
      leadMs: 30_000,
      declined: [],
    });
  });

  it("reads a decline-then-reaccept take as full, owing only the consented time", () => {
    const coverage = takeCoverage(
      [
        { startMs: 0, durationMs: 190_000 },
        { startMs: 290_000, durationMs: 300_000 },
      ],
      590_000,
      0,
      [{ startMs: 190_000, durationMs: 100_000 }],
    );
    expect(coverage).toEqual({
      kind: "full",
      takeMs: 490_000,
      keptMs: 490_000,
    });
  });

  it("still counts a real hole outside the declined span", () => {
    const coverage = takeCoverage(
      [
        { startMs: 0, durationMs: 190_000 },
        { startMs: 300_000, durationMs: 290_000 },
      ],
      590_000,
      0,
      [{ startMs: 190_000, durationMs: 100_000 }],
    );
    expect(coverage).toMatchObject({
      kind: "partial",
      takeMs: 490_000,
      keptMs: 480_000,
      gaps: [{ startMs: 290_000, durationMs: 10_000 }],
    });
  });

  it("never reports more kept than owed when audio ran past a decline", () => {
    const coverage = takeCoverage(
      [{ startMs: 0, durationMs: 590_000 }],
      590_000,
      0,
      [{ startMs: 190_000, durationMs: 100_000 }],
    );
    expect(coverage).toEqual({
      kind: "full",
      takeMs: 490_000,
      keptMs: 490_000,
    });
  });

  it("does not count audio inside a declined span as kept when a real hole remains", () => {
    const coverage = takeCoverage(
      [
        { startMs: 0, durationMs: 45_000 },
        { startMs: 60_000, durationMs: 20_000 },
      ],
      100_000,
      0,
      [{ startMs: 40_000, durationMs: 20_000 }],
    );
    expect(coverage).toMatchObject({
      kind: "partial",
      takeMs: 80_000,
      keptMs: 60_000,
      gaps: [{ startMs: 80_000, durationMs: 20_000 }],
    });
  });

  it("lets the host's partial check read the windows too", () => {
    const rows = [
      {
        take_index: 0,
        segment_index: 0,
        join_offset_ms: 0,
        byte_length: 44 + 190_000 * 96,
      },
      {
        take_index: 0,
        segment_index: 1,
        join_offset_ms: 290_000,
        byte_length: 44 + 300_000 * 96,
      },
    ] as never;
    const snapshot = {
      take_index: 0,
      state: "stopped",
      participants: [{ participant_id: "g", consented_wall_ms: 301_000 }],
    } as unknown as RecordSnapshot;
    expect(partialCoverage(rows, take, snapshot, "g")).toBeNull();
  });
});

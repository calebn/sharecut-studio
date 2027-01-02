import { describe, expect, it } from "vitest";
import { recordSnapshot } from "../test/fixtures";
import {
  acked,
  held,
  host,
  me,
  other,
  ROW_PCM_MS,
  remoteRow,
  stopped,
  upload,
} from "../test/guestRoomFixtures";
import {
  deviceWork,
  type OwnTakeOutcome,
  ownSaving,
  ownTakeOutcome,
} from "./guestTakeOutcome";
import type { LocalKeeper } from "./upload/useLocalKeeper";

const heldSpans = (
  spans: { startMs: number; durationMs: number }[],
): LocalKeeper => ({
  kind: "read",
  found: true,
  settled: true,
  takes: new Map([[0, { segments: 2, spans, unsent: true }]]),
});

const timed = (lengthMs: number) =>
  recordSnapshot({
    state: "stopped",
    take_index: 0,
    takes: [
      {
        take_index: 0,
        session_start_wall_ms: 1_000,
        session_start_iso: "t",
        stopped_wall_ms: 1_000 + lengthMs,
        pauses: [],
        consented_participant_ids: ["p_g"],
      },
    ] as never,
    participants: [host, me, other],
  });

const windows = (
  spans: [number, number][],
  reports: Record<number, Record<string, number>> = {},
) =>
  recordSnapshot({
    state: "stopped",
    take_index: spans.length - 1,
    takes: spans.map(([start, stop], index) => ({
      take_index: index,
      session_start_wall_ms: start,
      session_start_iso: "t",
      stopped_wall_ms: stop,
      pauses: [],
      consented_participant_ids: ["p_g"],
      ...(reports[index] ? { segment_reports: reports[index] } : {}),
    })) as never,
    participants: [host, me, other],
  });

const outcomeOf = (
  over: Partial<Parameters<typeof ownTakeOutcome>[0]> = {},
): OwnTakeOutcome | null =>
  ownTakeOutcome({
    snapshot: stopped(),
    me,
    upload: upload(),
    local: held([]),
    captureSettled: true,
    accessEnded: false,
    ...over,
  });

describe("ownTakeOutcome", () => {
  it("owes nothing for a discarded take, whose files stay on the device", () => {
    const kept = windows([
      [1_000, 11_000],
      [20_000, 30_000],
    ]);
    const takes = kept.takes ?? [];
    const snapshot = {
      ...kept,
      takes: [takes[0]!, { ...takes[1]!, discarded: true }],
    };
    const local: LocalKeeper = {
      kind: "read",
      found: true,
      settled: true,
      takes: new Map([
        [
          0,
          {
            segments: 1,
            spans: [{ startMs: 0, durationMs: 10_000 }],
            unsent: false,
          },
        ],
        [
          1,
          {
            segments: 1,
            spans: [{ startMs: 0, durationMs: 10_000 }],
            unsent: true,
          },
        ],
      ]),
    };
    const acked = upload({
      takes: new Map([[0, { segments: 1, acked: true, landed: true }]]),
    });
    expect(outcomeOf({ snapshot, local, upload: acked })).toEqual({
      kind: "saved",
    });
    const only = {
      ...snapshot,
      takes: snapshot.takes.map((t) => ({ ...t, discarded: true })),
    };
    expect(outcomeOf({ snapshot: only, local, upload: upload() })).toBeNull();
  });

  it("is saved once the host holds every segment with audio the device holds", () => {
    expect(
      outcomeOf({ upload: acked([[0, 2]]), local: held([[0, 2]]) }),
    ).toEqual({ kind: "saved" });
  });

  it("does not read a stale acknowledgement as saved when the device holds more", () => {
    expect(
      outcomeOf({ upload: acked([[0, 1]]), local: held([[0, 2]]) }),
    ).toEqual({ kind: "saving", percent: undefined });
  });

  it("reads a take whose mic stopped for part of it as partly saved, with whole seconds", () => {
    expect(
      outcomeOf({
        snapshot: timed(902_000),
        upload: acked([[0, 2]]),
        local: heldSpans([
          { startMs: 0, durationMs: 400_000 },
          { startMs: 542_000, durationMs: 360_000 },
        ]),
      }),
    ).toEqual({
      kind: "partly-saved",
      take: 1,
      keptSec: 760,
      takeSec: 902,
      missingSec: 142,
    });
  });

  it("does not count time before a mid-take consent as missing", () => {
    expect(
      outcomeOf({
        snapshot: timed(60_000),
        me: { ...me, consented_wall_ms: 21_000 },
        upload: acked([[0, 2]]),
        local: heldSpans([{ startMs: 20_000, durationMs: 40_000 }]),
      }),
    ).toEqual({ kind: "saved" });
  });

  it("keeps a take partly saved when the guest tapped Join again after losing the mic in the same take", () => {
    expect(
      outcomeOf({
        snapshot: timed(600_000),
        me: { ...me, consented_wall_ms: 301_000 },
        upload: acked([[0, 2]]),
        local: heldSpans([{ startMs: 0, durationMs: 60_000 }]),
      }),
    ).toEqual({
      kind: "partly-saved",
      take: 1,
      keptSec: 60,
      takeSec: 600,
      missingSec: 540,
    });
  });

  it("measures a mid-take consent's partly saved take from the consent", () => {
    expect(
      outcomeOf({
        snapshot: timed(60_000),
        me: { ...me, consented_wall_ms: 21_000 },
        upload: acked([[0, 2]]),
        local: heldSpans([{ startMs: 30_000, durationMs: 30_000 }]),
      }),
    ).toEqual({
      kind: "partly-saved",
      take: 1,
      keptSec: 30,
      takeSec: 40,
      missingSec: 10,
    });
  });

  it("reads seams under 1.5 seconds as saved", () => {
    expect(
      outcomeOf({
        snapshot: timed(60_000),
        upload: acked([[0, 2]]),
        local: heldSpans([
          { startMs: 0, durationMs: 30_000 },
          { startMs: 30_800, durationMs: 29_200 },
        ]),
      }),
    ).toEqual({ kind: "saved" });
  });

  it("blocks saved while an earlier take on the device is still unsent", () => {
    const local: LocalKeeper = {
      kind: "read",
      found: true,
      settled: true,
      takes: new Map([
        [0, { segments: 1, spans: [], unsent: true }],
        [1, { segments: 1, spans: [], unsent: true }],
      ]),
    };
    expect(
      outcomeOf({
        snapshot: stopped(["p_g"], 1),
        upload: acked([[1, 1]]),
        local,
      }),
    ).toEqual({ kind: "saving", percent: 100 });
  });

  it("reports not recorded for a take with no audio on the device even though an earlier take was acknowledged", () => {
    expect(
      outcomeOf({
        snapshot: stopped(["p_g"], 1),
        upload: acked([[0, 1]]),
        local: held([[0, 1]]),
      }),
    ).toEqual({ kind: "not-recorded", take: 2 });
  });

  it("reports not recorded for the only take with no audio, and says so again after a reload", () => {
    expect(outcomeOf({ local: held([]) })).toEqual({
      kind: "not-recorded",
      take: 1,
    });
  });

  it("never reads a take as not recorded before capture settled or before a settled read", () => {
    expect(outcomeOf({ captureSettled: false })).toEqual({ kind: "finishing" });
    expect(outcomeOf({ local: held([], { settled: false }) })).toEqual({
      kind: "saving",
    });
  });

  it("never reads a device that has not been read yet as saved or not recorded", () => {
    expect(
      outcomeOf({ upload: acked([[0, 1]]), local: { kind: "unknown" } }),
    ).toEqual({ kind: "saving" });
  });

  it("reads a device the scan could not read as saved only when the host acknowledged every segment the pass saw", () => {
    const unreadable: LocalKeeper = { kind: "unreadable" };
    expect(outcomeOf({ upload: acked([[0, 1]]), local: unreadable })).toEqual({
      kind: "saved",
    });
    expect(outcomeOf({ upload: upload(), local: unreadable })).toEqual({
      kind: "saving",
    });
    expect(
      outcomeOf({
        upload: upload({
          takes: new Map([[0, { segments: 1, acked: false, landed: false }]]),
        }),
        local: unreadable,
      }),
    ).toEqual({ kind: "saving" });
    expect(
      outcomeOf({
        snapshot: stopped(["p_g"], 1),
        upload: upload({
          takes: new Map([
            [0, { segments: 1, acked: false, landed: false }],
            [1, { segments: 1, acked: true, landed: false }],
          ]),
        }),
        local: unreadable,
      }),
    ).toEqual({ kind: "saving" });
  });

  it("holds saved back while an earlier take on the device is still unsent", () => {
    expect(
      outcomeOf({
        snapshot: stopped(["p_g"], 1),
        upload: acked([[1, 1]]),
        local: held([
          [0, 1],
          [1, 1],
        ]),
      }),
    ).toEqual({ kind: "saving", percent: 100 });
  });

  it("uses the latest take the guest was on, and nothing for a guest who was on none", () => {
    const earlier = recordSnapshot({
      state: "stopped",
      take_index: 1,
      takes: [
        { take_index: 0, consented_participant_ids: ["p_g"] },
        { take_index: 1, consented_participant_ids: ["p_o"] },
      ] as never,
      participants: [host, me, other],
    });
    expect(
      outcomeOf({
        snapshot: earlier,
        upload: acked([[0, 1]]),
        local: held([[0, 1]]),
      }),
    ).toEqual({ kind: "saved" });
    expect(outcomeOf({ snapshot: stopped(["p_o"]) })).toBeNull();
  });

  it("is null before the take stops, without an upload, and for no guest", () => {
    expect(
      outcomeOf({ snapshot: recordSnapshot({ state: "recording" }) }),
    ).toBeNull();
    expect(outcomeOf({ upload: null })).toBeNull();
    expect(outcomeOf({ me: null })).toBeNull();
  });

  it("softens a stranded recoverable take to needs-finish until pressed, keeping real failures as failed", () => {
    const local = held([[0, 1]]);
    expect(
      outcomeOf({
        local,
        upload: upload({ acked: 1, total: 3, error: "offline" }),
      }),
    ).toEqual({ kind: "failed" });
    expect(outcomeOf({ local, upload: upload({ recoverable: true }) })).toEqual(
      { kind: "needs-finish" },
    );
    expect(
      outcomeOf({
        local,
        upload: upload({
          recoverable: true,
          error: "Incomplete partial segment recovered on Finish saving.",
        }),
      }),
    ).toEqual({ kind: "needs-finish" });
    expect(
      outcomeOf({
        local,
        upload: upload({ recoverable: true }),
        accessEnded: true,
      }),
    ).toEqual({ kind: "failed" });
    expect(
      outcomeOf({
        local,
        upload: upload({ total: 3, recoverable: true, uploading: true }),
      }),
    ).toEqual({ kind: "saving", percent: undefined });
  });

  it("carries the upload percentage only once the pass has seen every segment the device holds", () => {
    const sending = upload({
      acked: 1,
      total: 3,
      uploading: true,
      takes: new Map([[0, { segments: 2, acked: false, landed: false }]]),
    });
    expect(outcomeOf({ upload: sending, local: held([[0, 2]]) })).toEqual({
      kind: "saving",
      percent: 33,
    });
    expect(outcomeOf({ upload: sending, local: held([[0, 3]]) })).toEqual({
      kind: "saving",
      percent: undefined,
    });
  });
});

describe("ownTakeOutcome across takes", () => {
  const spanLocal = (
    perTake: [number, { startMs: number; durationMs: number }[]][],
  ): LocalKeeper => ({
    kind: "read",
    found: true,
    settled: true,
    takes: new Map(
      perTake.map(([take, spans]) => [
        take,
        { segments: 1, spans, unsent: true },
      ]),
    ),
  });

  it("keeps an earlier partly saved take partly saved after the guest consents again for a later take", () => {
    expect(
      outcomeOf({
        snapshot: windows([
          [0, 60_000],
          [100_000, 160_000],
          [200_000, 260_000],
        ]),
        me: { ...me, consented_wall_ms: 205_000 },
        upload: acked([
          [0, 1],
          [1, 1],
          [2, 1],
        ]),
        local: spanLocal([
          [0, [{ startMs: 0, durationMs: 60_000 }]],
          [1, [{ startMs: 0, durationMs: 20_000 }]],
          [2, [{ startMs: 5_000, durationMs: 55_000 }]],
        ]),
      }),
    ).toEqual({
      kind: "partly-saved",
      take: 2,
      keptSec: 20,
      takeSec: 60,
      missingSec: 40,
    });
  });

  it("reads a late joiner's full take as saved after a later consent re-stamps them", () => {
    const local = spanLocal([[0, [{ startMs: 300_000, durationMs: 300_000 }]]]);
    const base = {
      snapshot: windows([[0, 600_000]]),
      upload: acked([[0, 1]]),
      local,
    };
    expect(
      outcomeOf({ ...base, me: { ...me, consented_wall_ms: 710_000 } }),
    ).toEqual({ kind: "saved" });
    expect(
      outcomeOf({ ...base, me: { ...me, consented_wall_ms: null } }),
    ).toEqual({ kind: "saved" });
  });

  it("keeps a take partly saved when the mic died 40 s into it and the guest consented again for the next take", () => {
    expect(
      outcomeOf({
        snapshot: windows([
          [0, 60_000],
          [100_000, 160_000],
          [200_000, 260_000],
        ]),
        me: { ...me, consented_wall_ms: 205_000 },
        upload: acked([
          [0, 1],
          [1, 1],
          [2, 1],
        ]),
        local: spanLocal([
          [0, [{ startMs: 0, durationMs: 60_000 }]],
          [1, [{ startMs: 0, durationMs: 40_000 }]],
          [2, [{ startMs: 0, durationMs: 60_000 }]],
        ]),
      }),
    ).toEqual({
      kind: "partly-saved",
      take: 2,
      keptSec: 40,
      takeSec: 60,
      missingSec: 20,
    });
  });

  it("keeps a take partly saved when the guest consented before it and the first audio is 20 s late", () => {
    expect(
      outcomeOf({
        snapshot: windows([[100_000, 160_000]]),
        me: { ...me, consented_wall_ms: 50_000 },
        upload: acked([[0, 1]]),
        local: spanLocal([[0, [{ startMs: 20_000, durationMs: 40_000 }]]]),
      }),
    ).toEqual({
      kind: "partly-saved",
      take: 1,
      keptSec: 40,
      takeSec: 60,
      missingSec: 20,
    });
  });

  it("reports the worst take, so an unrecorded earlier take is not hidden by a good later one", () => {
    expect(
      outcomeOf({
        snapshot: windows([
          [0, 60_000],
          [100_000, 160_000],
        ]),
        upload: acked([[1, 1]]),
        local: spanLocal([[1, [{ startMs: 0, durationMs: 60_000 }]]]),
      }),
    ).toEqual({ kind: "not-recorded", take: 1 });
  });

  it("reports a partly saved earlier take over a good later one, and not recorded over partly saved", () => {
    const partlyFirst = outcomeOf({
      snapshot: windows([
        [0, 60_000],
        [100_000, 160_000],
      ]),
      upload: acked([
        [0, 1],
        [1, 1],
      ]),
      local: spanLocal([
        [0, [{ startMs: 0, durationMs: 30_000 }]],
        [1, [{ startMs: 0, durationMs: 60_000 }]],
      ]),
    });
    expect(partlyFirst).toEqual({
      kind: "partly-saved",
      take: 1,
      keptSec: 30,
      takeSec: 60,
      missingSec: 30,
    });
    expect(
      outcomeOf({
        snapshot: windows([
          [0, 60_000],
          [100_000, 160_000],
        ]),
        upload: acked([[0, 1]]),
        local: spanLocal([[0, [{ startMs: 0, durationMs: 30_000 }]]]),
      }),
    ).toEqual({
      kind: "not-recorded",
      take: 2,
      shortfalls: [
        { kind: "partly-saved", take: 1, keptSec: 30, takeSec: 60 },
        { kind: "not-recorded", take: 2 },
      ],
    });
  });

  it("lists every short take, in take order, when more than one came up short", () => {
    expect(
      outcomeOf({
        snapshot: windows([
          [0, 60_000],
          [100_000, 160_000],
          [200_000, 260_000],
        ]),
        upload: acked([
          [0, 1],
          [1, 1],
          [2, 1],
        ]),
        local: spanLocal([
          [0, [{ startMs: 0, durationMs: 60_000 }]],
          [1, [{ startMs: 0, durationMs: 20_000 }]],
          [2, [{ startMs: 0, durationMs: 45_000 }]],
        ]),
      }),
    ).toEqual({
      kind: "partly-saved",
      take: 2,
      keptSec: 20,
      takeSec: 60,
      missingSec: 40,
      shortfalls: [
        { kind: "partly-saved", take: 2, keptSec: 20, takeSec: 60 },
        { kind: "partly-saved", take: 3, keptSec: 45, takeSec: 60 },
      ],
    });
  });

  it("reads a guest removed from the roster by a consent revoke as saved once their audio is acknowledged", () => {
    expect(
      outcomeOf({
        snapshot: stopped(["p_o"]),
        upload: acked([[0, 1]]),
        local: held([[0, 1]]),
      }),
    ).toEqual({ kind: "saved" });
  });

  it("leaves a guest removed from the roster with no outcome while their audio is still unsent", () => {
    expect(
      outcomeOf({
        snapshot: stopped(["p_o"]),
        upload: upload({
          takes: new Map([[0, { segments: 1, acked: false, landed: false }]]),
        }),
        local: held([[0, 1]]),
      }),
    ).toBeNull();
  });
});

describe("ownTakeOutcome with the server's word", () => {
  it("does not read a take as not recorded when the host holds acknowledged rows for it and the device holds none", () => {
    expect(
      outcomeOf({
        snapshot: windows([[0, 60_000]], { 0: { p_g: 1 } }),
        upload: upload({ remote: [remoteRow(0)] }),
        local: held([]),
      }),
    ).toEqual({ kind: "saved" });
  });

  it("reads the host's rows for coverage when the device holds none", () => {
    expect(
      outcomeOf({
        snapshot: windows([[0, 60_000]], { 0: { p_g: 1 } }),
        upload: upload({
          remote: [remoteRow(0, { byte_length: ROW_PCM_MS(30_000) })],
        }),
        local: held([]),
      }),
    ).toEqual({
      kind: "partly-saved",
      take: 1,
      keptSec: 30,
      takeSec: 60,
      missingSec: 30,
    });
  });

  it("keeps saving, not not-recorded, while the host reports segments for the take that have not all landed", () => {
    expect(
      outcomeOf({
        snapshot: windows([[0, 60_000]], { 0: { p_g: 2 } }),
        upload: upload({ remote: [remoteRow(0)] }),
        local: held([]),
      }),
    ).toEqual({ kind: "saving" });
  });

  it("reads a nonzero report with no acknowledged rows and nothing on the device as lost, not saving", () => {
    expect(
      outcomeOf({
        snapshot: windows([[0, 60_000]], { 0: { p_g: 1 } }),
        upload: upload(),
        local: held([]),
      }),
    ).toEqual({ kind: "failed" });
    expect(
      outcomeOf({
        snapshot: windows([[0, 60_000]], { 0: { p_g: 1 } }),
        upload: upload({ remote: [remoteRow(0, { file_ack: false })] }),
        local: held([]),
      }),
    ).toEqual({ kind: "failed" });
  });

  it("does not read acknowledged host rows that hold only the header as saved", () => {
    expect(
      outcomeOf({
        snapshot: windows([[0, 60_000]], { 0: { p_g: 1 } }),
        upload: upload({ remote: [remoteRow(0, { byte_length: 44 })] }),
        local: held([]),
      }),
    ).toEqual({ kind: "not-recorded", take: 1 });
  });

  it("reads a partly kept take as partly saved when the device scan was unreadable but the host acknowledged it", () => {
    expect(
      outcomeOf({
        snapshot: windows([[0, 60_000]], { 0: { p_g: 1 } }),
        upload: acked([[0, 1]], {
          remote: [remoteRow(0, { byte_length: ROW_PCM_MS(45_000) })],
        }),
        local: { kind: "unreadable" },
      }),
    ).toEqual({
      kind: "partly-saved",
      take: 1,
      keptSec: 45,
      takeSec: 60,
      missingSec: 15,
    });
  });

  it("reads a take the host was told held nothing as not recorded when the scan was unreadable", () => {
    expect(
      outcomeOf({
        snapshot: windows([[0, 60_000]], { 0: { p_g: 0 } }),
        upload: upload(),
        local: { kind: "unreadable" },
      }),
    ).toEqual({ kind: "not-recorded", take: 1 });
  });
});

describe("ownTakeOutcome once access has ended", () => {
  it("judges each take on its own acknowledgement instead of waiting on an unsent earlier one", () => {
    expect(
      outcomeOf({
        snapshot: stopped(["p_g"], 1),
        upload: acked([[1, 1]]),
        local: held([
          [0, 1],
          [1, 1],
        ]),
        accessEnded: true,
      }),
    ).toEqual({ kind: "failed" });
  });

  it("reads acknowledged takes as saved and unsent ones as saving before access ends", () => {
    const input = {
      snapshot: stopped(["p_g"], 1),
      upload: acked([[1, 1]]),
      local: held([
        [0, 1],
        [1, 1],
      ]),
    };
    expect(outcomeOf(input)).toEqual({ kind: "saving", percent: 100 });
    expect(
      outcomeOf({
        ...input,
        upload: acked([
          [0, 1],
          [1, 1],
        ]),
        accessEnded: true,
      }),
    ).toEqual({ kind: "saved" });
  });

  it("reads a take the host never fully got as failed when the device scan could not be read", () => {
    const unreadable: LocalKeeper = { kind: "unreadable" };
    expect(
      outcomeOf({ upload: upload(), local: unreadable, accessEnded: true }),
    ).toEqual({ kind: "failed" });
    expect(
      outcomeOf({
        upload: upload({
          takes: new Map([[0, { segments: 1, acked: false, landed: false }]]),
        }),
        local: unreadable,
        accessEnded: true,
      }),
    ).toEqual({ kind: "failed" });
  });

  it("keeps an unreadable device's saved and not recorded answers", () => {
    const unreadable: LocalKeeper = { kind: "unreadable" };
    expect(
      outcomeOf({
        upload: acked([[0, 1]]),
        local: unreadable,
        accessEnded: true,
      }),
    ).toEqual({ kind: "saved" });
    expect(
      outcomeOf({
        snapshot: windows([[1_000, 61_000]], { 0: { p_g: 0 } }),
        local: unreadable,
        accessEnded: true,
      }),
    ).toEqual({ kind: "not-recorded", take: 1 });
  });

  it("reads a take the host holds only part of as failed, not saving, once the device is scanned", () => {
    const reported = windows([[0, 60_000]], { 0: { p_g: 2 } });
    for (const local of [
      { kind: "unreadable" } as const,
      held([]),
    ] satisfies LocalKeeper[]) {
      expect(
        outcomeOf({
          snapshot: reported,
          upload: upload({ remote: [remoteRow(0)] }),
          local,
          accessEnded: true,
        }),
      ).toEqual({ kind: "failed" });
    }
    expect(
      outcomeOf({
        snapshot: reported,
        upload: upload(),
        local: { kind: "unreadable" },
        accessEnded: true,
      }),
    ).toEqual({ kind: "failed" });
    expect(
      outcomeOf({
        snapshot: reported,
        upload: upload({ remote: [remoteRow(0)] }),
        local: { kind: "unknown" },
        accessEnded: true,
      }),
    ).toEqual({ kind: "saving" });
  });

  it("keeps saving while the device has not been read yet", () => {
    expect(
      outcomeOf({
        upload: acked([[0, 1]]),
        local: { kind: "unknown" },
        accessEnded: true,
      }),
    ).toEqual({ kind: "saving" });
  });
});

describe("deviceWork", () => {
  const sending = upload({ total: 1, pending: true });

  it("holds Leave while an upload is in flight", () => {
    expect(deviceWork({ kind: "saving" }, sending, held([[0, 1]]))).toEqual({
      uploading: true,
      verifying: false,
    });
  });

  it("neither holds nor claims an upload for an acknowledged take whose device is still unread", () => {
    expect(
      deviceWork({ kind: "saving" }, upload({ total: 1, fileAck: true }), {
        kind: "unknown",
      }),
    ).toEqual({ uploading: false, verifying: true });
  });

  it("holds nothing once the take is saved, not recorded or failed", () => {
    for (const outcome of [
      { kind: "saved" },
      { kind: "not-recorded", take: 1 },
      { kind: "failed" },
    ] as const) {
      expect(deviceWork(outcome, sending, held([]))).toEqual({
        uploading: false,
        verifying: false,
      });
    }
  });
});

describe("ownSaving", () => {
  it("follows the guest's own take outcome", () => {
    expect(ownSaving(null)).toBeNull();
    expect(ownSaving({ kind: "finishing" })).toBe("saving");
    expect(ownSaving({ kind: "saving" })).toBe("saving");
    expect(ownSaving({ kind: "saving", percent: 25 })).toEqual({
      done: 25,
      total: 100,
    });
    expect(ownSaving({ kind: "saved" })).toBe("saved");
    expect(ownSaving({ kind: "needs-finish" })).toBe("needs-finish");
    expect(ownSaving({ kind: "failed" })).toBe("failed");
    expect(ownSaving({ kind: "not-recorded", take: 2 })).toBe("not-recorded");
  });
});

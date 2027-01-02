import { describe, expect, it } from "vitest";
import { first } from "../test/at";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import {
  type CreateRoomHoldInput,
  createRoomHold,
  type EndUnsaved,
  endRoomAsk,
  endRoomReadiness,
  excuseOf,
  pruneExcuse,
  unsavedOf,
} from "./endRoom";
import {
  CREATE_HELD_LIVE,
  CREATE_HELD_OPEN_RECORD,
  CREATE_HELD_PRESENT,
  CREATE_HELD_UNCHECKED,
  createHeldSaving,
} from "./hostControls";
import type { RecordSnapshot, TakeState } from "./types";

const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Hana",
});
const ava = recordParticipant({ participant_id: "g1", display_name: "Ava" });
const gone = { ...ava, connected: false };

const take = (ids: string[], extra: Partial<TakeState> = {}): TakeState => ({
  take_index: 0,
  session_start_wall_ms: 0,
  session_start_iso: "",
  pauses: [],
  consented_participant_ids: ids,
  segment_reports: ids.includes("p_host") ? { p_host: 1 } : {},
  ...extra,
});

const row = (
  participant_id: string,
  fields: {
    take_index?: number;
    segment_index?: number;
    landed?: boolean;
    land_failed?: boolean;
    file_ack?: boolean;
  } = { landed: true, file_ack: true },
) => ({
  take_index: 0,
  segment_index: 0,
  participant_id,
  acked_parts: [0],
  ...fields,
});

const SAVED: EndUnsaved = { takes: 0, saving: 0, stalled: 0 };
const ok = {
  fetchedAfterStop: true,
  hostKeeper: { settled: true, error: null },
  unsaved: SAVED,
};
const room = (over: Partial<RecordSnapshot> = {}) =>
  recordSnapshot({
    state: "stopped",
    take_index: 0,
    participants: [host, ava],
    takes: [take(["p_host", "g1"])],
    ...over,
  });
const both = [row("p_host"), row("g1")];
const status = (
  snapshot: RecordSnapshot | null,
  rows: Parameters<typeof endRoomReadiness>[1],
  options: Partial<Parameters<typeof endRoomReadiness>[2]> = {},
) => endRoomReadiness(snapshot, rows, { ...ok, ...options }).status;

describe("endRoomReadiness", () => {
  it("knows nothing without a snapshot or with a state it does not know", () => {
    expect(status(null, [])).toBe("unknown");
    expect(status(recordSnapshot({ state: "weird" as never }), [])).toBe(
      "unknown",
    );
  });

  it("passes an idle room that never recorded with nothing fetched", () => {
    const idle = recordSnapshot({
      state: "lobby",
      take_index: -1,
      participants: [host],
    });
    expect(status(idle, [], { fetchedAfterStop: false, unsaved: null })).toBe(
      "ready",
    );
  });

  it("waits for a take that is recording or paused", () => {
    expect(status(room({ state: "recording" }), both)).toBe("waiting");
    expect(status(room({ state: "paused" }), both)).toBe("waiting");
  });

  it("passes when every owed participant has landed", () => {
    expect(status(room(), both)).toBe("ready");
  });

  describe("early passes", () => {
    it("waits when the host row is absent but a guest has landed", () => {
      expect(status(room(), [row("g1")])).toBe("waiting");
    });

    it("waits when the current take has no rows but an earlier take landed", () => {
      const second = room({
        take_index: 1,
        takes: [
          take(["p_host", "g1"]),
          take(["p_host", "g1"], { take_index: 1 }),
        ],
      });
      expect(status(second, both)).toBe("waiting");
      const now = both.map((r) => ({ ...r, take_index: 1 }));
      expect(status(second, [...both, ...now])).toBe("ready");
    });

    it("waits when an earlier take has an owed guest with no rows at all", () => {
      const second = room({
        take_index: 1,
        takes: [take(["p_host", "g1"]), take(["p_host"], { take_index: 1 })],
      });
      const rows = [row("p_host"), { ...row("p_host"), take_index: 1 }];
      expect(
        status(second, rows, { unsaved: { takes: 1, saving: 1, stalled: 0 } }),
      ).toBe("waiting");
    });

    it("waits for an earlier take that has not landed", () => {
      const second = room({
        take_index: 1,
        takes: [
          take(["p_host", "g1"]),
          take(["p_host", "g1"], { take_index: 1 }),
        ],
      });
      const now = both.map((r) => ({ ...r, take_index: 1 }));
      const earlier = [row("g1", { file_ack: true, landed: false })];
      expect(
        status(second, [...earlier, ...now], {
          unsaved: { takes: 1, saving: 0, stalled: 0 },
        }),
      ).toBe("waiting");
    });

    it("waits on rows polled before the stop", () => {
      expect(status(room(), both, { fetchedAfterStop: false })).toBe("waiting");
    });

    it("waits until a state read has answered, and never reads a missing one as saved", () => {
      expect(status(room(), both, { unsaved: null })).toBe("waiting");
      expect(unsavedOf(room())).toBeNull();
      expect(unsavedOf(room({ unlanded_takes: 0 }))).toEqual(SAVED);
    });

    it("holds the end for a participant who declined mid-take, outside the take's roster", () => {
      const declined = room({
        takes: [take(["p_host"])],
        participants: [host, ava],
      });
      const rows = [
        row("p_host"),
        row("g1", { file_ack: true, landed: false }),
      ];
      expect(status(declined, rows)).toBe("waiting");
    });

    it("holds the end for a guest who resumed after a pause and uploaded only one segment", () => {
      const resumed = room({
        takes: [
          take(["p_host", "g1"], {
            pauses: [{ seq: 1, pause_wall_ms: 10, resume_wall_ms: 20 }],
            stopped_wall_ms: 90,
          }),
        ],
      });
      expect(status(resumed, both)).toBe("waiting");
      expect(
        status(resumed, [...both, { ...row("g1"), segment_index: 1 }]),
      ).toBe("ready");
    });

    it("does not count a Resume at the stop itself as another segment", () => {
      const stoppedWhilePaused = room({
        takes: [
          take(["p_host", "g1"], {
            pauses: [{ seq: 1, pause_wall_ms: 10, resume_wall_ms: 90 }],
            stopped_wall_ms: 90,
          }),
        ],
      });
      expect(status(stoppedWhilePaused, both)).toBe("ready");
    });

    it("waits for a segment a participant reported but has not landed", () => {
      const reported = room({
        takes: [take(["p_host", "g1"], { segment_reports: { g1: 2 } })],
      });
      expect(status(reported, both)).toBe("waiting");
      expect(
        status(reported, [...both, { ...row("g1"), segment_index: 1 }]),
      ).toBe("ready");
    });
  });

  it("does not require someone outside the roster who has no rows", () => {
    expect(status(room({ takes: [take(["g1"])] }), [row("g1")])).toBe("ready");
  });

  it("fails on a land_failed row", () => {
    expect(
      endRoomReadiness(
        room(),
        [...both, row("g1", { file_ack: true, land_failed: true })],
        ok,
      ),
    ).toMatchObject({ status: "failed", code: "land_failed" });
  });

  it("waits while the host keeper is finalizing and fails when it errored", () => {
    expect(
      status(room(), both, { hostKeeper: { settled: false, error: null } }),
    ).toBe("waiting");
    expect(
      endRoomReadiness(room(), [row("g1")], {
        ...ok,
        hostKeeper: { settled: true, error: "disk full" },
      }),
    ).toMatchObject({ status: "failed", code: "keeper_error" });
  });

  it("ignores a leftover keeper error once the host's recording has landed", () => {
    expect(
      status(room(), both, {
        hostKeeper: { settled: true, error: "disk full" },
      }),
    ).toBe("ready");
  });

  it("does not owe a segment the server does not expect", () => {
    const noReport = room({
      takes: [take(["p_host", "g1"], { segment_reports: {} })],
    });
    expect(status(noReport, [row("g1")])).toBe("ready");
    const zero = room({
      takes: [
        take(["p_host", "g1"], { segment_reports: { p_host: 1, g1: 0 } }),
      ],
    });
    expect(status(zero, [row("p_host")])).toBe("ready");
  });

  describe("the host's own recording", () => {
    const unreported = () =>
      room({ takes: [take(["p_host", "g1"], { segment_reports: { g1: 1 } })] });

    it("is owed once the host's keeper recorded the take, before any report or row", () => {
      expect(
        status(unreported(), [row("g1")], {
          hostKeeper: { settled: true, error: null, ran: true },
        }),
      ).toBe("waiting");
      expect(
        status(unreported(), [row("g1"), row("p_host")], {
          hostKeeper: { settled: true, error: null, ran: true },
        }),
      ).toBe("ready");
    });

    it("is not owed when no keeper of this device recorded it, as the server expects", () => {
      expect(status(unreported(), [row("g1")])).toBe("ready");
    });

    it("fails on a keeper error without a landed host row, whatever the report says", () => {
      expect(
        status(unreported(), [row("g1")], {
          hostKeeper: { settled: true, error: "disk full" },
        }),
      ).toBe("failed");
    });
  });

  describe("someone the host chose to end without", () => {
    it("is waited for again once they are connected and uploading", () => {
      const back = room({ participants: [host, { ...ava, connected: true }] });
      const uploading = { ...row("g1"), landed: false, file_ack: false };
      expect(
        status(back, [row("p_host"), uploading], {
          excuse: ["g1"],
          unsaved: { takes: 1, saving: 1, stalled: 0 },
        }),
      ).toBe("waiting");
    });
  });

  it("counts a guest's resumes from consent at 0 when the server has no consent time", () => {
    const resumed = room({
      takes: [
        take(["p_host", "g1"], {
          segment_reports: { p_host: 1 },
          stopped_wall_ms: 900,
          pauses: [{ pause_wall_ms: 100, resume_wall_ms: 200 } as never],
        }),
      ],
      participants: [
        host,
        { ...ava, joined_wall_ms: 500, consented_wall_ms: null },
      ],
    });
    expect(status(resumed, [row("p_host"), row("g1")])).toBe("waiting");
  });

  it("owes a person who is only in the take's segment reports, not its consented list", () => {
    const reportOnly = room({
      takes: [take(["p_host"], { segment_reports: { p_host: 1, g1: 1 } })],
    });
    expect(status(reportOnly, [row("p_host")])).toBe("waiting");
    expect(status(reportOnly, both)).toBe("ready");
  });

  it("ignores a keeper error when the host's mic was not in the take", () => {
    const micOff = room({ takes: [take(["g1"])] });
    expect(
      status(micOff, [row("g1")], {
        hostKeeper: { settled: true, error: "disk full" },
      }),
    ).toBe("ready");
  });

  it("waits for pending live comments", () => {
    expect(status(room({ comments: [{ id: "c1" } as never] }), both)).toBe(
      "waiting",
    );
  });

  it("does not wait on comments a saved take already put on the timeline", () => {
    const comment = (id: string, landed?: boolean) =>
      ({
        id,
        take_index: 0,
        recording_ms: 0,
        pressed_wall_ms: 0,
        author: "g1",
        body: "",
        landed,
      }) as const;
    expect(status(room({ comments: [comment("c1", true)] }), both)).toBe(
      "ready",
    );
    expect(
      status(
        room({ comments: [comment("c1", true), comment("c2", false)] }),
        both,
      ),
    ).toBe("waiting");
    const idle = recordSnapshot({
      state: "lobby",
      take_index: -1,
      participants: [host],
    });
    const opts = { fetchedAfterStop: false, unsaved: null };
    expect(status({ ...idle, comments: [comment("c1", true)] }, [], opts)).toBe(
      "ready",
    );
    expect(status({ ...idle, comments: [comment("c1")] }, [], opts)).toBe(
      "waiting",
    );
  });

  describe("the server's counts", () => {
    it("waits while a take is saving or not on the timeline, and fails on a stalled recording", () => {
      expect(status(room(), both, { unsaved: { ...SAVED, saving: 1 } })).toBe(
        "waiting",
      );
      expect(status(room(), both, { unsaved: { ...SAVED, takes: 1 } })).toBe(
        "waiting",
      );
      expect(
        endRoomReadiness(room(), both, {
          ...ok,
          unsaved: { ...SAVED, stalled: 1 },
        }),
      ).toMatchObject({ status: "failed", code: "stalled" });
    });
  });

  describe("a participant who left before their recording saved", () => {
    const left = () => room({ participants: [host, gone] });

    it("is lost only once nobody else is being waited for", () => {
      expect(endRoomReadiness(left(), [row("p_host")], ok)).toMatchObject({
        status: "lost",
        people: [{ participant_id: "g1", name: "Ava" }],
      });
      expect(status(left(), [])).toBe("waiting");
      expect(status(room(), [row("p_host")])).toBe("waiting");
    });

    it("is lost with a partial row too", () => {
      expect(
        status(left(), [
          row("p_host"),
          row("g1", { file_ack: false, landed: false }),
        ]),
      ).toBe("lost");
    });

    it("passes once the host chose to end without them, but not over someone else's stalled recording", () => {
      const rows = [row("p_host")];
      expect(
        status(left(), rows, {
          excuse: ["g1"],
          unsaved: { takes: 1, saving: 0, stalled: 1 },
        }),
      ).toBe("ready");
      expect(
        endRoomReadiness(left(), rows, {
          ...ok,
          excuse: ["g1"],
          unsaved: { takes: 1, saving: 0, stalled: 2 },
        }),
      ).toMatchObject({ status: "failed", code: "stalled" });
      expect(
        status(left(), rows, {
          excuse: ["g1"],
          unsaved: { takes: 2, saving: 0, stalled: 1 },
        }),
      ).toBe("waiting");
    });
  });

  it("ends silently without a removed guest who recorded but never uploaded a row", () => {
    const removed = room({ participants: [host, { ...ava, removed: true }] });
    expect(status(removed, [row("p_host")])).toBe("ready");
  });

  it("still waits for a removed guest who has a row that has not landed", () => {
    const removed = room({ participants: [host, { ...ava, removed: true }] });
    expect(
      status(removed, [
        row("p_host"),
        row("g1", { file_ack: true, landed: false }),
      ]),
    ).toBe("waiting");
  });

  it("lets the host end without a removed guest whose send has not finished", () => {
    const removed = room({
      participants: [host, { ...gone, removed: true }],
    });
    const rows = [row("p_host"), row("g1", { file_ack: false, landed: false })];
    const unsaved = { takes: 1, saving: 1, stalled: 0 };

    expect(status(removed, rows, { unsaved })).toBe("lost");
    expect(status(removed, rows, { unsaved, excuse: ["g1"] })).toBe("ready");
  });

  describe("a discarded take", () => {
    const rows1 = [
      row("p_host", { take_index: 1, landed: true, file_ack: true }),
      row("g1", { take_index: 1, landed: true, file_ack: true }),
    ];
    // Take 0 was thrown away (its rows are gone); take 1 is the current, stopped take.
    const after = (
      flag: boolean | undefined,
      over: Partial<RecordSnapshot> = {},
    ) =>
      room({
        take_index: 1,
        takes: [
          take(["p_host", "g1"], { take_index: 0, discarded: flag }),
          take(["p_host", "g1"], { take_index: 1 }),
        ],
        ...over,
      });
    const saving = { takes: 1, saving: 1, stalled: 0 };

    it("is not owed while the next take saves: waiting, then ready", () => {
      const partial = [first(rows1)];
      expect(status(after(true), partial, { unsaved: saving })).toBe("waiting");
      expect(status(after(true), rows1, { unsaved: saving })).toBe("waiting");
      expect(status(after(true), rows1)).toBe("ready");
    });

    it("never turns into lost for a guest who left, which the same room without the flag does", () => {
      // g1 only took part in take 0; the host's take 1 is the one the server still counts.
      const solo = (flag: boolean | undefined) =>
        after(flag, {
          participants: [host, gone],
          takes: [
            take(["p_host", "g1"], { take_index: 0, discarded: flag }),
            take(["p_host"], { take_index: 1 }),
          ],
        });
      const rows = [row("p_host"), first(rows1)];
      const counted = { takes: 1, saving: 0, stalled: 0 };
      expect(status(solo(true), rows, { unsaved: counted })).toBe("waiting");
      expect(status(solo(true), rows)).toBe("ready");
      expect(status(solo(false), rows, { unsaved: counted })).toBe("lost");
      expect(status(solo(undefined), rows, { unsaved: counted })).toBe("lost");
    });

    it("treats an absent flag as the old behavior", () => {
      expect(status(after(undefined), rows1)).toBe(status(after(false), rows1));
      expect(
        status(after(undefined), [first(rows1)], { unsaved: saving }),
      ).toBe("waiting");
    });

    it("leaves a discarded current take out, with no unsaved takes", () => {
      const only = room({
        takes: [take(["p_host", "g1"], { discarded: true })],
        participants: [host, gone],
      });
      expect(status(only, [])).toBe("ready");
    });

    it("does not raise keeper_error for a discarded current take", () => {
      const only = room({
        takes: [take(["p_host", "g1"], { discarded: true })],
      });
      expect(
        endRoomReadiness(only, [], {
          ...ok,
          hostKeeper: { settled: true, error: "boom" },
        }).status,
      ).toBe("ready");
      expect(
        endRoomReadiness(room(), [], {
          ...ok,
          hostKeeper: { settled: true, error: "boom" },
        }),
      ).toMatchObject({ status: "failed", code: "keeper_error" });
    });

    it("ignores a land_failed row of a discarded take", () => {
      const stale = [row("g1", { take_index: 0, land_failed: true }), ...rows1];
      expect(status(after(true), stale)).toBe("ready");
      expect(status(after(false), stale)).toBe("failed");
    });

    it("still owes a partial recording in a take that was kept", () => {
      const kept = room({
        take_index: 1,
        participants: [host, gone],
        takes: [
          take(["p_host", "g1"], {
            take_index: 0,
            segment_reports: { p_host: 1, g1: 2 },
          }),
          take(["p_host", "g1"], { take_index: 1 }),
        ],
      });
      const partial = [
        row("p_host"),
        row("g1", { segment_index: 0, landed: true }),
        ...rows1,
      ];
      expect(status(kept, partial, { unsaved: saving })).toBe("lost");
      expect(
        status({ ...kept, participants: [host, ava] }, partial, {
          unsaved: saving,
        }),
      ).toBe("waiting");
    });

    it("names connected guests who still need to press Finish saving before generic saving", () => {
      const snap = room({
        participants: [host, { ...ava, recovery_pending: true }],
      });
      expect(
        endRoomReadiness(snap, [row("p_host")], {
          ...ok,
          unsaved: { takes: 1, saving: 1, stalled: 0 },
        }),
      ).toEqual({
        status: "waiting",
        reason: "Ava needs to press Finish saving.",
      });
    });

    it("still names the guest of a stalled current take", () => {
      expect(
        endRoomReadiness(after(true), rows1, {
          ...ok,
          unsaved: { takes: 1, saving: 0, stalled: 1 },
        }),
      ).toMatchObject({ status: "failed", code: "stalled" });
    });

    it("does not let a discarded take inflate what an excused guest accounts for", () => {
      // Guest g1 is gone and excused; only take 1 is short for them. The discarded take 0 must not
      // count a second excused take that would hide a real saving take.
      const left = after(true, { participants: [host, gone] });
      const rows = [row("p_host"), first(rows1)];
      expect(
        status(left, rows, {
          excuse: ["g1"],
          unsaved: { takes: 2, saving: 2, stalled: 0 },
        }),
      ).toBe("waiting");
      expect(
        status(after(false, { participants: [host, gone] }), rows, {
          excuse: ["g1"],
          unsaved: { takes: 2, saving: 2, stalled: 0 },
        }),
      ).toBe("ready");
    });
  });

  describe("what the server counts beyond the rows", () => {
    const twoTakes = () =>
      room({
        take_index: 1,
        participants: [host, gone],
        takes: [
          take(["p_host", "g1"]),
          take(["p_host", "g1"], { take_index: 1 }),
        ],
      });
    const hostRows = [row("p_host"), { ...row("p_host"), take_index: 1 }];
    const lostBoth = { excuse: ["g1"] };

    it("does not let the excused guest's missing audio cover another unsaved take", () => {
      const landedFirst = [...hostRows, row("g1")];
      expect(
        status(twoTakes(), landedFirst, {
          ...lostBoth,
          unsaved: { takes: 1, saving: 0, stalled: 1 },
        }),
      ).toBe("ready");
      expect(
        status(twoTakes(), landedFirst, {
          ...lostBoth,
          unsaved: { takes: 2, saving: 0, stalled: 1 },
        }),
      ).toBe("waiting");
    });

    it("lets the excused guest's own takes and segments stand in the counts, once each", () => {
      expect(
        status(twoTakes(), hostRows, {
          ...lostBoth,
          unsaved: { takes: 2, saving: 0, stalled: 2 },
        }),
      ).toBe("ready");
      expect(
        status(twoTakes(), hostRows, {
          ...lostBoth,
          unsaved: { takes: 2, saving: 0, stalled: 3 },
        }),
      ).toBe("failed");
    });

    it("does not wait out the grace for a take only the excused guest is saving", () => {
      expect(
        status(room({ participants: [host, gone] }), [row("p_host")], {
          ...lostBoth,
          unsaved: { takes: 1, saving: 1, stalled: 0 },
        }),
      ).toBe("ready");
      expect(
        status(twoTakes(), hostRows, {
          ...lostBoth,
          unsaved: { takes: 2, saving: 3, stalled: 0 },
        }),
      ).toBe("waiting");
    });

    it("does not wait for a discarded earlier take the server no longer counts", () => {
      const discarded = room({
        take_index: 1,
        participants: [host, ava],
        takes: [
          take(["p_host", "g1"]),
          take(["p_host", "g1"], { take_index: 1 }),
        ],
      });
      const now = both.map((r) => ({ ...r, take_index: 1 }));
      expect(status(discarded, now)).toBe("ready");
    });
  });

  it("falls back to consented participants when the snapshot has no take roster", () => {
    const bare = recordSnapshot({
      state: "stopped",
      take_index: 0,
      participants: [host, ava],
    });
    expect(status(bare, [row("g1")])).toBe("waiting");
    expect(status(bare, both)).toBe("ready");
  });
});

describe("endRoomAsk", () => {
  const guest = (id: string, over = {}) =>
    recordParticipant({ participant_id: id, display_name: id, ...over });
  const lobby = (people: ReturnType<typeof guest>[]) =>
    recordSnapshot({
      state: "lobby",
      take_index: -1,
      participants: [host, ...people],
    });

  it("ends an idle empty room on one tap", () => {
    expect(endRoomAsk(lobby([])).needsConfirm).toBe(false);
  });

  it("counts connected guests only, not producers, the disconnected or the removed", () => {
    const ask = endRoomAsk(
      lobby([
        guest("a"),
        guest("b", { connected: false }),
        guest("c", { removed: true }),
        guest("d", { role: "producer" }),
      ]),
    );
    expect(ask).toMatchObject({
      guests: 1,
      needsConfirm: true,
      title: "End room for 1 guest?",
      message: "Everyone in it is sent out.",
    });
  });

  it("warns in End room confirm when stopped connected guests need to press Finish saving", () => {
    const one = endRoomAsk(
      recordSnapshot({
        state: "stopped",
        participants: [
          host,
          guest("a", { display_name: "Ava", recovery_pending: true }),
        ],
      }),
    );
    expect(one).toMatchObject({
      guests: 1,
      needsConfirm: true,
      title: "End room for 1 guest?",
      message:
        "Ava still needs to press Finish saving. Everyone in it is sent out.",
    });
    const two = endRoomAsk(
      recordSnapshot({
        state: "stopped",
        participants: [
          host,
          guest("a", { display_name: "Ava", recovery_pending: true }),
          guest("b", { display_name: "Bo", recovery_pending: true }),
        ],
      }),
    );
    expect(two.message).toBe(
      "Ava and Bo still need to press Finish saving. Everyone in it is sent out.",
    );
  });

  it("words guests in the plural and a running or paused take with the save", () => {
    for (const state of ["recording", "paused"] as const) {
      expect(
        endRoomAsk(
          recordSnapshot({
            state,
            participants: [host, guest("a"), guest("b")],
          }),
        ),
      ).toMatchObject({
        needsConfirm: true,
        title: "End room for 2 guests?",
        message: "Recording stops and saves.",
      });
    }
  });

  it("asks for a lone host's take, and for a producer alone", () => {
    expect(
      endRoomAsk(recordSnapshot({ state: "paused", participants: [host] })),
    ).toMatchObject({
      needsConfirm: true,
      title: "End room?",
      message: "Recording stops and saves.",
    });
    expect(endRoomAsk(lobby([guest("p", { role: "producer" })]))).toMatchObject(
      { needsConfirm: true, guests: 0, title: "End room?" },
    );
  });
});

describe("createRoomHold", () => {
  const input = (
    over: Partial<CreateRoomHoldInput> = {},
  ): CreateRoomHoldInput => ({
    snapshot: room({ participants: [host, gone] }),
    lookup: "found",
    endedSessionId: null,
    unsaved: SAVED,
    rows: both,
    hostKeeper: { settled: true, error: null },
    ...over,
  });
  const holds = (over: Partial<CreateRoomHoldInput>, reason: string) =>
    expect(createRoomHold(input(over))).toEqual({ kind: "hold", reason });
  const goes = (over: Partial<CreateRoomHoldInput> = {}) =>
    expect(createRoomHold(input(over))).toEqual({ kind: "go" });

  it("goes for the first room: no snapshot and the server confirms none", () => {
    goes({ snapshot: null, lookup: "none" });
  });

  it.each(["checking", "failed", "found", null])(
    "holds with no snapshot while the lookup is %s",
    (lookup) => holds({ snapshot: null, lookup }, CREATE_HELD_UNCHECKED),
  );

  it("goes when the only take was discarded, though a guest left before it saved", () => {
    const only = (flag: boolean) =>
      room({
        participants: [host, gone],
        takes: [take(["p_host", "g1"], { discarded: flag })],
      });
    goes({ snapshot: only(true), rows: [] });
    expect(
      createRoomHold(input({ snapshot: only(false), rows: [] })).kind,
    ).toBe("hold");
  });

  it("goes only when the snapshot room was just ended", () => {
    goes({
      snapshot: room({ state: "recording" }),
      endedSessionId: "sess-1",
    });
  });

  it("holds a live room whatever a cached room list says", () => {
    holds({ snapshot: room({ state: "recording" }) }, CREATE_HELD_LIVE);
  });

  it.each(["recording", "paused"] as const)(
    "holds while the take is %s",
    (state) =>
      holds(
        { snapshot: room({ state, participants: [host] }) },
        CREATE_HELD_LIVE,
      ),
  );

  it.each([
    ["a connected guest", ava],
    ["a lobby guest who has not consented", { ...ava, consented: false }],
    [
      "a producer",
      recordParticipant({ participant_id: "pr", role: "producer" }),
    ],
  ])("holds with %s in the room", (_name, person) =>
    holds(
      { snapshot: room({ participants: [host, person] }) },
      CREATE_HELD_PRESENT,
    ),
  );

  it("goes for an idle empty room with no take", () => {
    goes({
      snapshot: room({ state: "lobby", take_index: -1, participants: [host] }),
      rows: null,
      unsaved: null,
    });
  });

  it("goes for a saved room nobody is in", () => {
    goes();
  });

  it("holds while the server counts a take still saving", () => {
    holds(
      { unsaved: { takes: 1, saving: 1, stalled: 0 } },
      createHeldSaving("The server is still saving a take."),
    );
  });

  it("holds while a take is not on the timeline yet", () => {
    holds(
      { unsaved: { takes: 1, saving: 0, stalled: 0 } },
      createHeldSaving("A take is not on the timeline yet."),
    );
  });

  it("holds while the host's own keeper is unsettled or the file is not reported", () => {
    holds(
      { hostKeeper: { settled: false, error: null } },
      createHeldSaving("Finishing your own recording."),
    );
    holds(
      {
        rows: [row("g1")],
        hostKeeper: { settled: true, error: null, ran: true },
      },
      createHeldSaving("Saving your own recording."),
    );
  });

  it("holds on a failed landing and on a keeper error", () => {
    holds(
      { rows: [row("p_host"), row("g1", { land_failed: true })] },
      createHeldSaving("A recording did not reach the timeline."),
    );
    holds(
      { rows: [row("g1")], hostKeeper: { settled: true, error: "disk" } },
      createHeldSaving("Your own recording did not finish saving."),
    );
  });

  it("holds when a guest left before their recording saved, and never excuses them", () => {
    holds(
      { rows: [row("p_host")] },
      createHeldSaving("Ava left before their recording saved."),
    );
  });

  it("holds with Open Record when the status poll or the state read is missing", () => {
    holds({ rows: null }, CREATE_HELD_OPEN_RECORD);
    holds({ unsaved: null }, CREATE_HELD_OPEN_RECORD);
  });

  it("holds when comments have not reached the timeline", () => {
    holds(
      {
        snapshot: room({
          participants: [host, gone],
          comments: [{ id: "c1" }] as never,
        }),
      },
      createHeldSaving("Wait for the live comments to reach the timeline."),
    );
  });
});

describe("pruneExcuse", () => {
  const at = (people: ReturnType<typeof recordParticipant>[]) =>
    recordSnapshot({ participants: [host, ...people] });
  const stamped = (over: Partial<typeof ava>) => ({
    ...ava,
    connected_wall_ms: 1000,
    ...over,
  });

  it("stamps each id with the person's connect time, null when unknown", () => {
    expect(
      excuseOf(at([stamped({ connected: false })]), ["g1", "nobody"]),
    ).toEqual([
      { id: "g1", connectedAtMs: 1000, asOfNs: null },
      { id: "nobody", connectedAtMs: null, asOfNs: null },
    ]);
  });

  it("keeps someone who is still gone", () => {
    const excuse = [{ id: "g1", connectedAtMs: 1000 }];
    expect(pruneExcuse(at([stamped({ connected: false })]), excuse)).toEqual(
      excuse,
    );
  });

  it("drops someone who is connected again", () => {
    expect(
      pruneExcuse(at([stamped({ connected: true })]), [
        { id: "g1", connectedAtMs: 1000 },
      ]),
    ).toEqual([]);
  });

  it("drops someone whose connect stamp moved, even when they are gone again", () => {
    expect(
      pruneExcuse(
        at([stamped({ connected: false, connected_wall_ms: 2500 })]),
        [{ id: "g1", connectedAtMs: 1000 }],
      ),
    ).toEqual([]);
  });

  it("treats a stamp that appeared where there was none as a rejoin", () => {
    expect(
      pruneExcuse(at([stamped({ connected: false })]), [
        { id: "g1", connectedAtMs: null },
      ]),
    ).toEqual([]);
  });

  it("falls back to the connected flag only when both stamps are missing", () => {
    const noStamp = { ...ava, connected: false, connected_wall_ms: null };
    const excuse = [{ id: "g1", connectedAtMs: null }];
    expect(pruneExcuse(at([noStamp]), excuse)).toHaveLength(1);
    expect(pruneExcuse(at([{ ...noStamp, connected: true }]), excuse)).toEqual(
      [],
    );
    expect(
      pruneExcuse(at([noStamp]), [{ id: "g1", connectedAtMs: 1000 }]),
    ).toHaveLength(1);
  });

  it("ignores a snapshot older than the one the question came from", () => {
    const entry = { id: "g1", connectedAtMs: 1000, asOfNs: 500 };
    const older = recordSnapshot({
      server_time_ns: 100,
      participants: [host, stamped({ connected: true })],
    });
    expect(pruneExcuse(older, [entry])).toEqual([entry]);
    const newer = recordSnapshot({
      server_time_ns: 500,
      participants: [host, stamped({ connected: true })],
    });
    expect(pruneExcuse(newer, [entry])).toEqual([]);
  });

  it("keeps people the snapshot does not know and never mutates its input", () => {
    const excuse = [
      { id: "ghost", connectedAtMs: null },
      { id: "g1", connectedAtMs: 1000 },
    ];
    const copy = structuredClone(excuse);
    expect(pruneExcuse(at([stamped({ connected: true })]), excuse)).toEqual([
      { id: "ghost", connectedAtMs: null },
    ]);
    expect(excuse).toEqual(copy);
  });

  it("lets a rejoined guest who is short and gone again hold the room, which the stale excuse would not", () => {
    const rows = [row("p_host")];
    const snapshot = recordSnapshot({
      state: "stopped",
      take_index: 0,
      participants: [
        host,
        stamped({ connected: false, connected_wall_ms: 2500 }),
      ],
      takes: [take(["p_host", "g1"])],
    });
    const options = {
      fetchedAfterStop: true,
      hostKeeper: { settled: true, error: null },
      unsaved: { takes: 1, saving: 1, stalled: 0 },
    };
    const kept = [{ id: "g1", connectedAtMs: 1000 }];
    const stale = endRoomReadiness(snapshot, rows, {
      ...options,
      excuse: kept.map((entry) => entry.id),
    });
    const pruned = endRoomReadiness(snapshot, rows, {
      ...options,
      excuse: pruneExcuse(snapshot, kept).map((entry) => entry.id),
    });
    expect(stale.status).toBe("ready");
    expect(pruned.status).toBe("lost");
  });
});

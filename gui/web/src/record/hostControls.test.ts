import { describe, expect, it } from "vitest";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { TAKE_REASON } from "./deviceSheet";
import {
  END_ROOM_UNCHECKED_REASON,
  endGate,
  endRoomAsk,
  endRoomCheck,
  endRoomPrompt,
  endRoomReadiness,
  landGate,
  moreRoomToneReason,
  roomToneRoundLeftMs,
  startBlockerItems,
} from "./hostControls";

const ready = {
  storageReady: true,
  storageError: null,
  capturingRoomTone: false,
};

const segment = (fields: {
  file_ack?: boolean;
  landed?: boolean;
  land_failed?: boolean;
}) => ({
  take_index: 0,
  participant_id: "p_g",
  segment_index: 0,
  acked_parts: [0],
  ...fields,
});

describe("startBlockerItems", () => {
  it("has no room blocker when only the host is in the room", () => {
    const snap = recordSnapshot({ start_blockers: [] });
    expect(startBlockerItems(snap, ready)).toEqual([]);
  });

  it("says the room is still being joined before anyone is in it", () => {
    const snap = recordSnapshot({ start_blockers: [{ code: "no_recorder" }] });
    expect(startBlockerItems(snap, ready)).toEqual([
      { key: "no_recorder", text: "Joining the room." },
    ]);
  });

  it("adds this device's storage and room-tone readiness after the room", () => {
    const snap = recordSnapshot({
      start_blockers: [
        { code: "consent_pending", participant_id: "p_g", display_name: "Ava" },
      ],
    });
    expect(
      startBlockerItems(snap, {
        storageReady: false,
        storageError: "Storage is blocked.",
        capturingRoomTone: true,
      }).map((item) => item.text),
    ).toEqual([
      "Waiting for Ava to accept recording.",
      "Storage is blocked.",
      "Recording room tone. Start is available when it finishes.",
    ]);
    expect(
      startBlockerItems(recordSnapshot({ start_blockers: [] }), ready),
    ).toEqual([]);
  });
});

describe("startBlockerItems with the host mic off", () => {
  const off = { ...ready, storageReady: false, hostMicOff: true };
  const host = recordParticipant({
    participant_id: "p_host",
    role: "host",
    consented: false,
  });

  it("ignores this device's storage and room tone, and waits for a guest who has accepted", () => {
    const snap = recordSnapshot({ start_blockers: [], participants: [host] });
    expect(
      startBlockerItems(snap, { ...off, capturingRoomTone: true }),
    ).toEqual([
      {
        key: "nobody_recording",
        text: "Your mic is off. Start is available when a guest has accepted.",
      },
    ]);
  });

  it("has no blocker once a guest has accepted", () => {
    const snap = recordSnapshot({
      start_blockers: [],
      participants: [host, recordParticipant()],
    });
    expect(startBlockerItems(snap, off)).toEqual([]);
  });

  it("keeps the server's own blockers and does not add a second one", () => {
    const snap = recordSnapshot({
      start_blockers: [
        { code: "consent_pending", participant_id: "p_g", display_name: "Ava" },
      ],
      participants: [host, recordParticipant({ consented: null })],
    });
    expect(startBlockerItems(snap, off).map((item) => item.key)).toEqual([
      "consent:p_g",
    ]);
  });
});

describe("landGate", () => {
  it("refuses before the first take and while a take is open", () => {
    expect(landGate(recordSnapshot({ take_index: -1 }))).toEqual({
      enabled: false,
      reason: "Record a take first.",
    });
    expect(
      landGate(recordSnapshot({ state: "paused", take_index: 1 })),
    ).toEqual({
      enabled: false,
      reason: "Stop the take to land it on the timeline.",
    });
  });

  it("leaves the rest to the server once a take has stopped", () => {
    expect(
      landGate(recordSnapshot({ state: "stopped", take_index: 0 })),
    ).toEqual({ enabled: true });
  });
});

describe("endGate", () => {
  const stopped = recordSnapshot({ state: "stopped", take_index: 0 });

  it("allows ending a room with nothing recorded", () => {
    expect(
      endGate(recordSnapshot({ state: "lobby", take_index: -1 }), []),
    ).toEqual({
      enabled: true,
    });
  });

  it("waits for a running take", () => {
    expect(
      endGate(recordSnapshot({ state: "recording", take_index: 0 }), []),
    ).toEqual({ enabled: false, reason: "Stop the take first." });
  });

  it("blocks while any recording is unsaved or not on the timeline", () => {
    for (const segments of [
      null,
      [segment({ file_ack: false })],
      [segment({ file_ack: true, landed: false })],
      [
        segment({ file_ack: true, landed: true }),
        { ...segment({ file_ack: true, landed: false }), segment_index: 1 },
      ],
    ]) {
      expect(endGate(stopped, segments).enabled).toBe(false);
    }
  });

  it("blocks while no recording has reached the project yet", () => {
    expect(endGate(stopped, []).enabled).toBe(false);
  });

  it("blocks while live comments are waiting to land", () => {
    const withNote = recordSnapshot({
      state: "stopped",
      take_index: 0,
      comments: [{ id: "c1" } as never],
    });
    const gate = endGate(withNote, [segment({ file_ack: true, landed: true })]);
    expect(gate).toEqual({
      enabled: false,
      reason:
        "Wait for the live comments to reach the timeline before ending the session.",
    });
  });

  it("allows ending once every take has landed", () => {
    expect(
      endGate(stopped, [segment({ file_ack: true, landed: true })]),
    ).toEqual({ enabled: true });
  });
});

describe("endGate noun", () => {
  const stopped = recordSnapshot({ state: "stopped", take_index: 0 });

  it("says session by default and room when asked", () => {
    expect(endGate(stopped, null)).toEqual({
      enabled: false,
      reason:
        "Wait for every take to reach the timeline before ending the session.",
    });
    expect(endGate(stopped, null, "room")).toEqual({
      enabled: false,
      reason:
        "Wait for every take to reach the timeline before ending the room.",
    });
    const withNote = recordSnapshot({
      state: "stopped",
      take_index: 0,
      comments: [{ id: "c1" } as never],
    });
    expect(
      endGate(withNote, [segment({ file_ack: true, landed: true })], "room"),
    ).toEqual({
      enabled: false,
      reason:
        "Wait for the live comments to reach the timeline before ending the room.",
    });
  });
});

describe("endRoomCheck", () => {
  const landed = [segment({ file_ack: true, landed: true })];
  const guest = recordParticipant({ display_name: "Ava" });

  it("fails closed for every room without a known snapshot", () => {
    const blocked = { kind: "blocked", reason: END_ROOM_UNCHECKED_REASON };
    expect(endRoomCheck(null, [], "sess-1")).toEqual(blocked);
    expect(endRoomCheck(null, [], "other")).toEqual(blocked);
    const odd = recordSnapshot({ state: "weird" as never });
    expect(endRoomCheck(odd, [], "sess-1")).toEqual(blocked);
  });

  it("blocks the stage's room with the room wording while a take is unsaved", () => {
    expect(
      endRoomCheck(recordSnapshot({ state: "recording" }), [], "sess-1"),
    ).toEqual({ kind: "blocked", reason: "Stop the take first." });
    expect(
      endRoomCheck(
        recordSnapshot({ state: "stopped", take_index: 0 }),
        [],
        "sess-1",
      ),
    ).toEqual({
      kind: "blocked",
      reason:
        "Wait for every take to reach the timeline before ending the room.",
    });
  });

  it("acts at once for a room that is not the stage's and for an idle empty room", () => {
    const live = recordSnapshot({ state: "recording", participants: [guest] });
    expect(endRoomCheck(live, [], "other")).toEqual({ kind: "now" });
    expect(
      endRoomCheck(
        recordSnapshot({ state: "lobby", take_index: -1 }),
        [],
        "sess-1",
      ),
    ).toEqual({ kind: "now" });
  });

  it("asks when any connected non-host participant is in an open room", () => {
    const lobby = (people: ReturnType<typeof recordParticipant>[]) =>
      recordSnapshot({
        state: "stopped",
        take_index: 0,
        participants: [
          recordParticipant({
            participant_id: "p_host",
            role: "host" as never,
          }),
          ...people,
        ],
      });
    expect(endRoomCheck(lobby([guest]), landed, "sess-1")).toEqual({
      kind: "ask",
      names: ["Ava"],
    });
    const producer = recordParticipant({
      participant_id: "p_prod",
      role: "producer",
      display_name: "Pat",
    });
    expect(endRoomCheck(lobby([producer]), landed, "sess-1").kind).toBe("ask");
    const gone = recordParticipant({ connected: false });
    const removed = recordParticipant({ participant_id: "g2", removed: true });
    expect(endRoomCheck(lobby([gone, removed]), landed, "sess-1")).toEqual({
      kind: "now",
    });
  });
});

describe("endRoomPrompt", () => {
  it("names up to two people, then others", () => {
    expect(endRoomPrompt(["Ava"])).toBe("End the room? Ava is sent out.");
    expect(endRoomPrompt(["Ava", "Bo"])).toBe(
      "End the room? Ava and Bo are sent out.",
    );
    expect(endRoomPrompt(["Ava", "Bo", "Cy"])).toBe(
      "End the room? Ava, Bo and others are sent out.",
    );
    expect(endRoomPrompt([" "])).toBe(
      "End the room? Everyone in it is sent out.",
    );
  });
});

describe("moreRoomToneReason", () => {
  const open = {
    state: "lobby" as const,
    noRecorder: false,
    noAcceptedGuest: false,
    roundLeftMs: 0,
    hostCapturing: false,
  };

  it("lets a room in the lobby or stopped start a round", () => {
    expect(moreRoomToneReason(open)).toBeUndefined();
    expect(moreRoomToneReason({ ...open, state: "stopped" })).toBeUndefined();
  });

  it("holds a running or paused take first", () => {
    const all = {
      noRecorder: true,
      noAcceptedGuest: true,
      roundLeftMs: 5,
      hostCapturing: true,
    };
    expect(moreRoomToneReason({ ...open, ...all, state: "recording" })).toBe(
      TAKE_REASON,
    );
    expect(moreRoomToneReason({ ...open, ...all, state: "paused" })).toBe(
      TAKE_REASON,
    );
  });

  it("names the first of the remaining reasons", () => {
    const rest = {
      noRecorder: true,
      noAcceptedGuest: true,
      roundLeftMs: 5,
      hostCapturing: true,
    };
    expect(moreRoomToneReason({ ...open, ...rest })).toBe(
      "Room tone starts once someone has joined the room.",
    );
    expect(moreRoomToneReason({ ...open, ...rest, noRecorder: false })).toBe(
      "Room tone starts once a guest has accepted recording.",
    );
    expect(
      moreRoomToneReason({
        ...open,
        ...rest,
        noRecorder: false,
        noAcceptedGuest: false,
      }),
    ).toBe("Room tone is already recording.");
    expect(moreRoomToneReason({ ...open, hostCapturing: true })).toBe(
      "Your own room tone is recording.",
    );
  });
});

describe("roomToneRoundLeftMs", () => {
  it("counts the round down from the snapshot and stops at zero", () => {
    const snap = recordSnapshot({
      room_tone: {
        round: 1,
        requested_wall_ms: 1000,
        duration_ms: 60_000,
        participant_ids: ["p_g"],
      },
      countdown_left_ms: 4000,
    });
    expect(roomToneRoundLeftMs(snap, 1500)).toBe(2500);
    expect(roomToneRoundLeftMs(snap, 9000)).toBe(0);
  });

  it("is zero with no round, whatever the countdown field holds", () => {
    const snap = recordSnapshot({ room_tone: null, countdown_left_ms: 4000 });
    expect(roomToneRoundLeftMs(snap, 0)).toBe(0);
  });
});

describe("endRoomReadiness", () => {
  const take = (ids: string[], extra: Record<string, unknown> = {}) => ({
    take_index: 0,
    session_start_wall_ms: 0,
    session_start_iso: "",
    pauses: [],
    consented_participant_ids: ids,
    ...extra,
  });
  const host = recordParticipant({
    participant_id: "p_host",
    role: "host",
    display_name: "Hana",
  });
  const ava = recordParticipant({
    participant_id: "g1",
    display_name: "Ava",
  });
  const row = (
    participant_id: string,
    fields: {
      take_index?: number;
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
  const ok = {
    fetchedAfterStop: true,
    hostKeeper: { settled: true, error: null },
  };
  const room = (over: Parameters<typeof recordSnapshot>[0] = {}) =>
    recordSnapshot({
      state: "stopped",
      take_index: 0,
      participants: [host, ava],
      takes: [take(["p_host", "g1"])],
      ...over,
    });
  const both = [row("p_host"), row("g1")];

  it("knows nothing without a snapshot or with a state it does not know", () => {
    expect(endRoomReadiness(null, [], ok).status).toBe("unknown");
    expect(
      endRoomReadiness(recordSnapshot({ state: "weird" as never }), [], ok)
        .status,
    ).toBe("unknown");
  });

  it("passes an idle room that never recorded, with no poll needed", () => {
    const idle = recordSnapshot({
      state: "lobby",
      take_index: -1,
      participants: [host],
    });
    expect(
      endRoomReadiness(idle, [], { ...ok, fetchedAfterStop: false }),
    ).toEqual({ status: "ready" });
  });

  it("waits while a take is recording or paused", () => {
    for (const state of ["recording", "paused"] as const) {
      expect(endRoomReadiness(room({ state }), both, ok)).toMatchObject({
        status: "waiting",
        reason: "Stop the take first.",
      });
    }
  });

  it("passes once every owed participant has a landed row", () => {
    expect(endRoomReadiness(room(), both, ok)).toEqual({ status: "ready" });
  });

  it("does not pass early when the host row is absent but a guest has landed", () => {
    expect(endRoomReadiness(room(), [row("g1")], ok)).toMatchObject({
      status: "waiting",
      saved: 1,
      owed: 2,
    });
  });

  it("does not pass on an earlier take's rows when the current take has none", () => {
    const second = room({
      take_index: 1,
      takes: [
        take(["p_host", "g1"]),
        take(["p_host", "g1"], { take_index: 1 }),
      ],
    });
    expect(endRoomReadiness(second, both, ok)).toMatchObject({
      status: "waiting",
      saved: 0,
      owed: 2,
    });
    const landed = both.map((r) => ({ ...r, take_index: 1 }));
    expect(endRoomReadiness(second, [...both, ...landed], ok)).toEqual({
      status: "ready",
    });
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
    expect(endRoomReadiness(second, [...earlier, ...now], ok)).toMatchObject({
      status: "waiting",
      reason: "An earlier take is still saving.",
    });
  });

  it("does not pass on rows polled before the stop", () => {
    expect(
      endRoomReadiness(room(), both, { ...ok, fetchedAfterStop: false }),
    ).toMatchObject({ status: "waiting" });
  });

  it("does not require a participant who is not in the take's roster", () => {
    const micOff = room({ takes: [take(["g1"])] });
    expect(endRoomReadiness(micOff, [row("g1")], ok)).toEqual({
      status: "ready",
    });
  });

  it("waits for a segment a participant reported but has not landed", () => {
    const reported = room({
      takes: [take(["p_host", "g1"], { segment_reports: { g1: 2 } })],
    });
    expect(endRoomReadiness(reported, both, ok)).toMatchObject({
      status: "waiting",
    });
    const two = [...both, { ...row("g1"), segment_index: 1 }];
    expect(endRoomReadiness(reported, two, ok)).toEqual({ status: "ready" });
  });

  it("fails on a land_failed row, whichever take or person it is", () => {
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
      endRoomReadiness(room(), both, {
        ...ok,
        hostKeeper: { settled: false, error: null },
      }),
    ).toMatchObject({ status: "waiting" });
    // A latched error counts as settled to the keeper, but it never counts as saved here.
    expect(
      endRoomReadiness(room(), both, {
        ...ok,
        hostKeeper: { settled: true, error: "disk full" },
      }),
    ).toMatchObject({ status: "failed", code: "keeper_error" });
  });

  it("ignores a keeper error when the host's mic was not in the take", () => {
    const micOff = room({ takes: [take(["g1"])] });
    expect(
      endRoomReadiness(micOff, [row("g1")], {
        ...ok,
        hostKeeper: { settled: true, error: "disk full" },
      }),
    ).toEqual({ status: "ready" });
  });

  it("waits for pending live comments", () => {
    const withComment = room({
      comments: [{ id: "c1" } as never],
    });
    expect(endRoomReadiness(withComment, both, ok)).toMatchObject({
      status: "waiting",
      reason: "Wait for the live comments to reach the timeline.",
    });
  });

  it("uses the server's unlanded fields when the snapshot has them", () => {
    expect(
      endRoomReadiness(room({ unlanded_saving: 1 }), both, ok).status,
    ).toBe("waiting");
    expect(
      endRoomReadiness(room({ unlanded_take: true }), both, ok).status,
    ).toBe("waiting");
    expect(
      endRoomReadiness(room({ unlanded_stalled: 1 }), both, ok),
    ).toMatchObject({ status: "failed", code: "stalled" });
    expect(
      endRoomReadiness(
        room({ unlanded_take: false, unlanded_saving: 0, unlanded_stalled: 0 }),
        both,
        ok,
      ),
    ).toEqual({ status: "ready" });
  });

  it("calls a disconnected participant with nothing landed lost, only once nothing else is waiting", () => {
    const gone = room({
      participants: [host, { ...ava, connected: false }],
    });
    expect(endRoomReadiness(gone, [row("p_host")], ok)).toMatchObject({
      status: "lost",
      people: [{ participant_id: "g1", name: "Ava" }],
      saved: 1,
      owed: 2,
    });
    // The host's own row is still owed: keep waiting for that first.
    expect(endRoomReadiness(gone, [], ok)).toMatchObject({
      status: "waiting",
    });
    // A connected guest is waited for, not given up on.
    expect(endRoomReadiness(room(), [row("p_host")], ok)).toMatchObject({
      status: "waiting",
    });
  });

  it("treats a disconnected participant's unlanded row as lost too", () => {
    const gone = room({
      participants: [host, { ...ava, connected: false }],
    });
    expect(
      endRoomReadiness(
        gone,
        [row("p_host"), row("g1", { file_ack: false, landed: false })],
        ok,
      ).status,
    ).toBe("lost");
  });

  it("passes once the host chose to end without the lost person, and drops the server's counts for them", () => {
    const gone = room({
      participants: [host, { ...ava, connected: false }],
      unlanded_stalled: 1,
      unlanded_take: true,
    });
    expect(
      endRoomReadiness(gone, [row("p_host")], { ...ok, excuse: ["g1"] }),
    ).toEqual({ status: "ready" });
  });

  it("does not owe a removed participant", () => {
    const removed = room({
      participants: [host, { ...ava, removed: true }],
    });
    expect(endRoomReadiness(removed, [row("p_host")], ok)).toEqual({
      status: "ready",
    });
  });

  it("falls back to consented participants when the snapshot has no take roster", () => {
    const bare = recordSnapshot({
      state: "stopped",
      take_index: 0,
      participants: [host, ava],
    });
    expect(endRoomReadiness(bare, [row("g1")], ok).status).toBe("waiting");
    expect(endRoomReadiness(bare, both, ok)).toEqual({ status: "ready" });
  });
});

describe("endRoomAsk", () => {
  const host = recordParticipant({
    participant_id: "p_host",
    role: "host",
    display_name: "Hana",
  });
  const guest = (id: string, over = {}) =>
    recordParticipant({ participant_id: id, display_name: id, ...over });

  it("ends an idle empty room on one tap", () => {
    const ask = endRoomAsk(
      recordSnapshot({ state: "lobby", take_index: -1, participants: [host] }),
    );
    expect(ask.needsConfirm).toBe(false);
    expect(ask.guests).toBe(0);
  });

  it("counts connected guests, not the host, producers, the disconnected or the removed", () => {
    const ask = endRoomAsk(
      recordSnapshot({
        state: "lobby",
        participants: [
          host,
          guest("a"),
          guest("b", { connected: false }),
          guest("c", { removed: true }),
          guest("d", { role: "producer" }),
        ],
      }),
    );
    expect(ask.guests).toBe(1);
    expect(ask.sentOut).toBe(2);
    expect(ask.title).toBe("End room for 1 guest?");
  });

  it("words guests in the plural and a live take with the save", () => {
    const ask = endRoomAsk(
      recordSnapshot({
        state: "recording",
        participants: [host, guest("a"), guest("b")],
      }),
    );
    expect(ask).toMatchObject({
      needsConfirm: true,
      live: true,
      title: "End room for 2 guests?",
      message: "Recording stops and saves.",
    });
  });

  it("asks for a lone host recording or paused, and for a producer alone", () => {
    expect(
      endRoomAsk(recordSnapshot({ state: "paused", participants: [host] })),
    ).toMatchObject({
      needsConfirm: true,
      title: "End room?",
      message: "Recording stops and saves.",
    });
    expect(
      endRoomAsk(
        recordSnapshot({
          state: "stopped",
          participants: [host, guest("p", { role: "producer" })],
        }),
      ),
    ).toMatchObject({ needsConfirm: true, guests: 0, title: "End room?" });
  });
});

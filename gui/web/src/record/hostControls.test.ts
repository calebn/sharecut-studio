import { describe, expect, it } from "vitest";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { TAKE_REASON } from "./deviceSheet";
import {
  earlierRoomEndable,
  landGate,
  moreRoomToneReason,
  otherRoomEndable,
  roomToneRoundLeftMs,
  startBlockerItems,
} from "./hostControls";

const ready = {
  storageReady: true,
  storageError: null,
  capturingRoomTone: false,
  micMissing: false,
};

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
        micMissing: false,
      }).map((item) => item.text),
    ).toEqual([
      "Storage is blocked.",
      "Recording room tone. Start is available when it finishes.",
    ]);
    expect(
      startBlockerItems(recordSnapshot({ start_blockers: [] }), ready),
    ).toEqual([]);
  });
});

describe("a guest who has not joined", () => {
  it("is not a reason to disable Start", () => {
    const snap = recordSnapshot({
      start_blockers: [
        { code: "consent_pending", participant_id: "p_g", display_name: "Ava" },
      ],
    });
    expect(startBlockerItems(snap, ready)).toEqual([]);
  });
});

describe("startBlockerItems with the host mic off", () => {
  const off = { ...ready, storageReady: false };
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
      start_blockers: [{ code: "no_recorder" }],
      participants: [host],
    });
    expect(startBlockerItems(snap, off).map((item) => item.key)).toEqual([
      "no_recorder",
    ]);
  });

  it("gives the mic-off reason even while a guest who has not joined is pending", () => {
    const snap = recordSnapshot({
      start_blockers: [
        { code: "consent_pending", participant_id: "p_g", display_name: "Ava" },
      ],
      participants: [host, recordParticipant({ consented: null })],
    });
    expect(startBlockerItems(snap, off).map((item) => item.key)).toEqual([
      "nobody_recording",
    ]);
  });
});

describe("startBlockerItems with no working mic", () => {
  const host = recordParticipant({ participant_id: "p_host", role: "host" });
  const noMic = { ...ready, micMissing: true };

  it("waits for the mic while nobody else would be recorded", () => {
    const alone = recordSnapshot({ start_blockers: [], participants: [host] });
    expect(startBlockerItems(alone, noMic)).toEqual([
      {
        key: "nobody_recording",
        text: "Your mic isn't ready. Start is available when it is, or when a guest has accepted.",
      },
    ]);
    expect(startBlockerItems(alone, ready)).toEqual([]);
  });

  it("starts with an accepted guest, or with the host's mic off for a guest", () => {
    const guest = recordParticipant();
    expect(
      startBlockerItems(recordSnapshot({ participants: [host, guest] }), noMic),
    ).toEqual([]);
    expect(
      startBlockerItems(
        recordSnapshot({
          participants: [{ ...host, consented: false }, guest],
        }),
        noMic,
      ),
    ).toEqual([]);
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

describe("otherRoomEndable", () => {
  it.each(["lobby", "recording", "paused", "stopped"] as const)(
    "offers an earlier room while the stage room is %s",
    (state) => {
      const snap = recordSnapshot({ state });
      expect(otherRoomEndable(snap, "other")).toBe(true);
      expect(otherRoomEndable(snap, "sess-1")).toBe(false);
    },
  );

  it("offers nothing without a known snapshot", () => {
    expect(otherRoomEndable(null, "other")).toBe(false);
  });

  it("offers nothing for an unknown or inherited state", () => {
    for (const state of ["weird", "constructor", "toString"]) {
      const odd = recordSnapshot({ state: state as never });
      expect(otherRoomEndable(odd, "other")).toBe(false);
    }
  });
});

describe("earlierRoomEndable", () => {
  const older = { sessionId: "old", createdAt: "2026-11-01T10:00:00Z" };
  const newer = { sessionId: "new", createdAt: "2026-11-02T10:00:00Z" };
  const stageIsOld = recordSnapshot({ session_id: "old", state: "lobby" });

  it.each(["lobby", "recording", "paused", "stopped"] as const)(
    "offers the older of two rooms while the stage room is %s",
    (state) => {
      const snap = recordSnapshot({ session_id: "new", state });
      expect(earlierRoomEndable(snap, "old", [older, newer])).toBe(true);
    },
  );

  it("refuses the newest room even when the snapshot still names the old one", () => {
    expect(earlierRoomEndable(stageIsOld, "new", [older, newer])).toBe(false);
    expect(earlierRoomEndable(stageIsOld, "new", [newer, older])).toBe(false);
  });

  it("refuses the stage room and a null snapshot", () => {
    expect(earlierRoomEndable(stageIsOld, "old", [older, newer])).toBe(false);
    expect(earlierRoomEndable(null, "old", [older, newer])).toBe(false);
  });

  it("refuses a lone room, tied rooms and undated rooms", () => {
    const snap = recordSnapshot({ session_id: "other", state: "lobby" });
    expect(earlierRoomEndable(snap, "old", [older])).toBe(false);
    expect(
      earlierRoomEndable(snap, "old", [
        older,
        { sessionId: "tie", createdAt: older.createdAt },
      ]),
    ).toBe(false);
    expect(earlierRoomEndable(snap, "old", [older, { sessionId: "x" }])).toBe(
      false,
    );
    expect(earlierRoomEndable(snap, "old", [{ sessionId: "old" }, newer])).toBe(
      false,
    );
  });

  it("offers every room older than the newest", () => {
    const oldest = { sessionId: "oldest", createdAt: "2026-10-01T10:00:00Z" };
    const snap = recordSnapshot({ session_id: "new", state: "recording" });
    const rooms = [oldest, older, newer];
    expect(earlierRoomEndable(snap, "oldest", rooms)).toBe(true);
    expect(earlierRoomEndable(snap, "old", rooms)).toBe(true);
    expect(earlierRoomEndable(snap, "new", rooms)).toBe(false);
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

  it("holds while the Quiet please countdown runs, ahead of a round or the host's capture", () => {
    expect(moreRoomToneReason({ ...open, preRollLeftMs: 1200 })).toBe(
      "Quiet please is counting down.",
    );
    expect(
      moreRoomToneReason({ ...open, preRollLeftMs: 1200, roundLeftMs: 5 }),
    ).toBe("Quiet please is counting down.");
    expect(moreRoomToneReason({ ...open, preRollLeftMs: 0 })).toBeUndefined();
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

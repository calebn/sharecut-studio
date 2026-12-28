import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { liveItems } from "./inboxItems";
import {
  RECOVERY_LABEL,
  receivedCopy,
  recoveryDetail,
  recoveryEvents,
  recoveryInstructions,
  type ShownStatus,
  shownStatus,
  showsRecoveryStatus,
} from "./recoveryModel";
import type {
  InboxItem,
  RecordSessionParticipant,
  RecordSessionSummary,
  RecoveryStatus,
} from "./types";

const NOW = Date.parse("2026-12-24T12:00:00Z");
const LATER = "2027-01-02T12:00:00+00:00";
const PAST = "2026-12-01T12:00:00+00:00";

function item(over: Partial<InboxItem> = {}): InboxItem {
  return {
    envelope_id: "e1",
    state: "waiting",
    reason: "queued",
    kind: "take",
    take_index: 0,
    session_id: "s1",
    sent_at: "2026-12-24T09:12:00+00:00",
    delete_by: LATER,
    duration_ms: 1000,
    ...over,
  };
}

const attention = (over: Partial<InboxItem> = {}) =>
  item({ state: "needs_attention", reason: "other", ...over });
const quiet = attention({ reason: "no_key" });
const roomTone = item({ kind: "room_tone", take_index: null });

function person(
  over: Partial<RecordSessionParticipant> = {},
): RecordSessionParticipant {
  return {
    participant_id: "p_ava",
    display_name: "Ava",
    role: "guest",
    track_id: null,
    recovery_status: "received",
    missing_takes: [],
    landed_takes: [0],
    land_failed_takes: [],
    conflict_reason: null,
    recovery_link: null,
    ...over,
  };
}

const session = (who: RecordSessionParticipant): RecordSessionSummary => ({
  session_id: "s1",
  number: 1,
  planned_number: 1,
  name: null,
  state: "ended",
  target_kind: "end",
  takes: [{ take_index: 0, recording_ms: 1 }],
  participants: [who],
  landed: true,
  ended_at: "2026-12-24T10:00:00Z",
});

describe("shownStatus", () => {
  it.each<[string, RecoveryStatus, InboxItem[], ShownStatus]>([
    ["incomplete stays", "incomplete", [attention()], "incomplete"],
    ["sending stays", "sending", [attention()], "sending"],
    ["needs attention stays", "needs_attention", [item()], "needs_attention"],
    [
      "an attention item about a take",
      "received",
      [attention({ reason: "landed_different" })],
      "needs_attention",
    ],
    [
      "an attention item of an unknown kind",
      "not_recorded",
      [attention({ kind: null, take_index: null, reason: "unknown_session" })],
      "needs_attention",
    ],
    ["a waiting take", "received", [item()], "incomplete"],
    ["only the line that cannot tell", "received", [quiet], "not_confirmed"],
    [
      "the line that cannot tell on a not recorded",
      "not_recorded",
      [quiet],
      "not_recorded",
    ],
    ["room tone only", "received", [roomTone], "takes_received"],
    ["room tone on a not recorded", "not_recorded", [roomTone], "not_recorded"],
    ["no item", "received", [], "received"],
    [
      "an item past its date",
      "received",
      [item({ delete_by: PAST })],
      "received",
    ],
  ])("%s", (_name, recovery_status, inbox, shown) => {
    expect(shownStatus(person({ recovery_status, inbox }), NOW)).toBe(shown);
  });

  it.each<[string, InboxItem, ShownStatus]>([
    ["waiting room tone", roomTone, "room_tone_waiting"],
    [
      "room tone that needs the host",
      attention({ kind: "room_tone", take_index: null }),
      "needs_attention",
    ],
  ])(
    "never says takes were received from someone with none: %s",
    (_name, stored, shown) => {
      const who = person({ landed_takes: [], inbox: [stored] });
      expect(shownStatus(who, NOW)).toBe(shown);
      expect(showsRecoveryStatus(who, NOW)).toBe(true);
    },
  );

  it.each([
    ["with a take", [0]],
    ["with none", []],
  ])(
    "reads Not confirmed when saved room tone cannot be opened: %s",
    (_name, landed_takes) => {
      const who = person({
        landed_takes,
        room_tone: { state: "saved", track_id: "t1" },
        inbox: [
          attention({ kind: "room_tone", take_index: null, reason: "no_key" }),
        ],
      });
      expect(shownStatus(who, NOW)).toBe("not_confirmed");
    },
  );

  it.each(["held", "sending", "failed", "ask"] as const)(
    "does not read Received while room tone is %s",
    (state) => {
      const room_tone = { state, track_id: "t1" };
      expect(shownStatus(person({ room_tone }), NOW)).toBe("takes_received");
      expect(shownStatus(person({ room_tone, landed_takes: [] }), NOW)).toBe(
        "room_tone_waiting",
      );
    },
  );

  it.each(["saved", "kept"] as const)(
    "reads Received once room tone is %s",
    (state) => {
      const who = person({ room_tone: { state, track_id: "t1" } });
      expect(shownStatus(who, NOW)).toBe("received");
    },
  );

  it("shows a status for a listener whose audio is stored", () => {
    const listener = person({ landed_takes: [], inbox: [item()] });
    expect(showsRecoveryStatus(listener, NOW)).toBe(true);
    expect(RECOVERY_LABEL[shownStatus(listener, NOW)]).toBe("Incomplete");
  });

  it("never reads Received while a take is stored, held or missing", async () => {
    const takes = fc.uniqueArray(fc.nat(3), { maxLength: 3 });
    const items = fc.array(
      fc.record({
        state: fc.constantFrom("waiting" as const, "needs_attention" as const),
        reason: fc.constantFrom(
          "queued" as const,
          "no_key" as const,
          "record_damaged" as const,
          "landed_different" as const,
        ),
        kind: fc.constantFrom("take" as const, "room_tone" as const, null),
        take_index: fc.option(fc.nat(3)),
        delete_by: fc.constantFrom(LATER, PAST),
      }),
      { maxLength: 4 },
    );
    await fc.assert(
      fc.property(
        takes,
        takes,
        takes,
        items,
        (missing, held, notRecorded, inbox) => {
          const missingTakes = [...new Set([...missing, ...held])];
          // The server's order: missing outranks not recorded.
          const recovery_status: RecoveryStatus = missingTakes.length
            ? "incomplete"
            : notRecorded.length
              ? "not_recorded"
              : "received";
          const who = person({
            recovery_status,
            missing_takes: missingTakes,
            held_takes: held,
            not_recorded_takes: notRecorded,
            inbox: inbox.map((over) => item(over)),
          });
          if (shownStatus(who, NOW) === "received") {
            expect(missingTakes).toEqual([]);
            expect(held).toEqual([]);
            expect(
              liveItems(who.inbox, NOW).filter((i) => i.kind !== "room_tone"),
            ).toEqual([]);
          }
        },
      ),
    );
  });
});

describe("the detail line", () => {
  it("says both halves of a take partly held and partly absent", () => {
    const who = person({
      recovery_status: "incomplete",
      missing_takes: [0],
      held_takes: [0],
      partly_absent_takes: [0],
    });
    expect(recoveryDetail(who, NOW)).toBe(
      "Part of take 1 arrived but ShareCut hasn't finished adding it to the timeline. Part of take 1 not received yet.",
    );
  });

  it("names several partly absent takes", () => {
    const who = person({
      recovery_status: "incomplete",
      missing_takes: [0, 1],
      partly_absent_takes: [0, 1],
    });
    expect(recoveryDetail(who, NOW)).toBe(
      "Part of takes 1 and 2 not received yet.",
    );
  });

  it("adds a held take after the cause of another that needs attention", () => {
    const who = person({
      recovery_status: "needs_attention",
      land_failed_takes: [1],
      held_takes: [0],
      missing_takes: [0],
    });
    expect(recoveryDetail(who, NOW)).toBe(
      "The recording arrived but could not be placed on the timeline. 1 take arrived but ShareCut hasn't finished adding it to the timeline.",
    );
    expect(recoveryDetail({ ...who, recovery_status: "sending" }, NOW)).toBe(
      "Sending now. Their page has to stay open until it finishes. 1 take arrived but ShareCut hasn't finished adding it to the timeline.",
    );
  });

  it("leaves a take with a line out of the no-audio report", () => {
    const who = person({
      recovery_status: "not_recorded",
      landed_takes: [],
      not_recorded_takes: [0],
      inbox: [item()],
    });
    expect(recoveryDetail(who, NOW)).toBeNull();
    expect(recoveryDetail({ ...who, inbox: [] }, NOW)).toContain(
      "reported no audio for take 1.",
    );
  });
});

describe("the copied message", () => {
  it("does not say audio arrived on a line that cannot tell", () => {
    const who = person({ recovery_status: "not_recorded", inbox: [quiet] });
    expect(recoveryInstructions(who, "u", NOW)).toContain(
      "hasn't finished sending",
    );
    expect(
      recoveryInstructions({ ...who, inbox: [attention()] }, "u", NOW),
    ).toContain("isn't saved in my project yet");
  });
});

describe("the received toast", () => {
  const before = [session(person({ recovery_status: "incomplete" }))];
  const after = (inbox: InboxItem[]) => [session(person({ inbox }))];

  it("says takes when room tone of theirs is still stored", () => {
    const [event] = recoveryEvents(before, after([roomTone]), [], [], NOW);
    expect(event).toMatchObject({ kind: "received", takesOnly: true });
    expect(receivedCopy("Ava", true)).toBe("Takes received from Ava.");
  });

  it("stays silent about someone with no takes", () => {
    const none = [session(person({ landed_takes: [], inbox: [roomTone] }))];
    expect(recoveryEvents(before, none, [], [], NOW)).toEqual([]);
  });

  it("stays silent while the shown label is not Received", () => {
    expect(recoveryEvents(before, after([item()]), [], [], NOW)).toEqual([]);
  });

  it("stays silent when a line passes its date", () => {
    const stored = after([item({ reason: "take_open" })]);
    const expired = after([]);
    expect(recoveryEvents(stored, expired, [], [], NOW)).toEqual([]);
  });
});

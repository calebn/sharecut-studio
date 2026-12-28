import { describe, expect, it } from "vitest";
import { first } from "../test/at";
import {
  anyNeedsAttention,
  attentionCopy,
  canAddBack,
  canOfferLink,
  conflictCause,
  endedSessionsToDisplay,
  isPlacementConflict,
  LATE_PLACEMENT_NOTE,
  liveRoomToneAsks,
  owesAudio,
  RECOVERY_LABEL,
  receivedCopy,
  recoveryDetail,
  recoveryEvents,
  recoveryInstructions,
  sessionsOwingAudio,
  showsRecoveryStatus,
} from "./recoveryModel";
import type { RecordSessionParticipant, RecordSessionSummary } from "./types";

const person = (
  over: Partial<RecordSessionParticipant> = {},
): RecordSessionParticipant => ({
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
});

const NOW = Date.parse("2026-12-24T12:00:00Z");

const session = (
  id: string,
  over: Partial<RecordSessionSummary> = {},
): RecordSessionSummary => ({
  session_id: id,
  number: 1,
  planned_number: 1,
  name: null,
  state: "ended",
  target_kind: "end",
  takes: [{ take_index: 0, recording_ms: 60_000 }],
  participants: [person()],
  landed: true,
  ended_at: "2026-12-01T12:00:00Z",
  ...over,
});

describe("recoveryModel", () => {
  it("maps every recovery status to its plain-language label", () => {
    expect(RECOVERY_LABEL).toEqual({
      incomplete: "Incomplete",
      sending: "Sending",
      received: "Received",
      needs_attention: "Needs attention",
      not_recorded: "Not recorded",
      undone: "Not in the episode",
      takes_received: "Takes received",
      not_confirmed: "Not confirmed",
      room_tone_waiting: "Room tone waiting",
    });
  });

  it("offers a take that left the episode without calling it owed or announcing it", () => {
    const undone = person({
      recovery_status: "undone",
      landed_takes: [],
      undone_takes: [0, 2],
    });
    expect(owesAudio(undone)).toBe(false);
    expect(canAddBack(undone)).toBe(true);
    expect(canAddBack(person())).toBe(false);
    expect(recoveryDetail(undone, NOW)).toBe(
      "Takes 1 and 3 are saved but not in this version of the episode.",
    );
    expect(recoveryDetail({ ...undone, undone_takes: [1] }, NOW)).toBe(
      "Take 2 is saved but not in this version of the episode.",
    );
    const both = person({ ...undone, not_recorded_takes: [1] });
    expect(canOfferLink(both, NOW)).toBe(true);
    expect(canOfferLink(undone, NOW)).toBe(false);
    expect(recoveryDetail(both, NOW)).toContain(
      "Their browser reported no audio for take 2.",
    );
    const older = session("older", { participants: [undone], landed: false });
    const newer = session("newer");
    const shown = (roomOpen: boolean) =>
      endedSessionsToDisplay([older, newer], roomOpen, NOW).map(
        (one) => one.session_id,
      );
    expect(shown(false)).toEqual(["older", "newer"]);
    expect(shown(true)).toEqual([]);
    const back = session("older", { participants: [person()] });
    expect(recoveryEvents([older], [back], [], [], NOW)).toEqual([]);
  });

  it("reads a take the guest's browser reported no audio for as not recorded, not owed, with the link still offered", () => {
    const one = person({
      recovery_status: "not_recorded",
      landed_takes: [],
      not_recorded_takes: [1],
    });
    expect(showsRecoveryStatus(one, NOW)).toBe(true);
    expect(owesAudio(one)).toBe(false);
    expect(canOfferLink(one, NOW)).toBe(true);
    expect(recoveryDetail(one, NOW)).toBe(
      "Their browser reported no audio for take 2. If they recorded in another browser, send them a recovery link.",
    );
    expect(
      recoveryDetail(
        person({ recovery_status: "not_recorded", not_recorded_takes: [0, 2] }),
        NOW,
      ),
    ).toBe(
      "Their browser reported no audio for 2 takes. If they recorded in another browser, send them a recovery link.",
    );
    expect(
      recoveryDetail(
        person({
          role: "host",
          recovery_status: "not_recorded",
          not_recorded_takes: [0],
        }),
        NOW,
      ),
    ).toBe("This device reported no audio for take 1.");
    expect(
      canOfferLink(
        person({ role: "host", recovery_status: "not_recorded" }),
        NOW,
      ),
    ).toBe(false);
    expect(
      sessionsOwingAudio([session("s1", { participants: [one] })]),
    ).toEqual([]);
    const linked = {
      ...one,
      recovery_link: {
        id: "l1",
        token: "tok",
        url: "https://example.test/rec/tok",
        expires_at: null,
      },
    };
    expect(owesAudio(linked)).toBe(true);
    expect(
      sessionsOwingAudio([session("s1", { participants: [linked] })]).map(
        (s) => s.session_id,
      ),
    ).toEqual(["s1"]);
    expect(
      recoveryEvents(
        [session("s1", { participants: [linked] })],
        [session("s1", { participants: [person()] })],
        [],
        [],
        NOW,
      ).map((event) => event.kind),
    ).toEqual(["received"]);
  });

  it("hides recovery status for producers with no takes and shows it for recorded or non-received people", () => {
    expect(
      showsRecoveryStatus(
        person({
          role: "producer",
          landed_takes: [],
          recovery_status: "received",
        }),
        NOW,
      ),
    ).toBe(false);
    expect(showsRecoveryStatus(person({ landed_takes: [0] }), NOW)).toBe(true);
    expect(
      showsRecoveryStatus(
        person({ landed_takes: [], recovery_status: "incomplete" }),
        NOW,
      ),
    ).toBe(true);
  });

  it("offers recovery links only to incomplete, sending or not recorded guests", () => {
    expect(canOfferLink(person({ recovery_status: "incomplete" }), NOW)).toBe(
      true,
    );
    expect(canOfferLink(person({ recovery_status: "sending" }), NOW)).toBe(
      true,
    );
    expect(canOfferLink(person({ recovery_status: "received" }), NOW)).toBe(
      false,
    );
    expect(
      canOfferLink(person({ recovery_status: "needs_attention" }), NOW),
    ).toBe(false);
    expect(
      canOfferLink(
        person({ role: "host", recovery_status: "incomplete" }),
        NOW,
      ),
    ).toBe(false);
    expect(
      canOfferLink(
        person({ role: "producer", recovery_status: "incomplete" }),
        NOW,
      ),
    ).toBe(false);
  });

  it("keeps ended sessions owing audio visible even after a newer session opens or ends", () => {
    const s1 = session("s1", {
      number: 1,
      participants: [
        person({
          recovery_status: "incomplete",
          missing_takes: [0],
          landed_takes: [],
        }),
      ],
    });
    const s2Ended = session("s2", { number: 2 });
    const s3Open = session("s3", {
      state: "open",
      number: null,
      planned_number: 3,
    });

    expect(owesAudio(first(s1.participants))).toBe(true);
    expect(
      sessionsOwingAudio([s1, s2Ended, s3Open]).map((s) => s.session_id),
    ).toEqual(["s1"]);
    expect(
      endedSessionsToDisplay([s1, s2Ended], false, NOW).map(
        (s) => s.session_id,
      ),
    ).toEqual(["s1", "s2"]);
    expect(
      endedSessionsToDisplay([s1, s2Ended, s3Open], true, NOW).map(
        (s) => s.session_id,
      ),
    ).toEqual(["s1"]);
    expect(
      endedSessionsToDisplay([s2Ended, s3Open], true, NOW).map(
        (s) => s.session_id,
      ),
    ).toEqual([]);
  });

  it("formats recovery details, conflict causes, placement guidance, and ready-to-send instructions", () => {
    expect(
      recoveryDetail(
        person({
          recovery_status: "incomplete",
          missing_takes: [0, 1],
          absent_takes: [0, 1],
        }),
        NOW,
      ),
    ).toBe("2 takes not received yet.");
    expect(
      recoveryDetail(
        person({ recovery_status: "sending", missing_takes: [0] }),
        NOW,
      ),
    ).toContain("stay open");
    expect(
      recoveryDetail(person({ recovery_status: "received" }), NOW),
    ).toBeNull();

    const partial = person({
      recovery_status: "needs_attention",
      conflict_reason: "partial_already_placed",
    });
    expect(isPlacementConflict(partial)).toBe(true);
    expect(conflictCause(partial)).toContain("already on the timeline");

    const closed = person({
      recovery_status: "needs_attention",
      conflict_reason: "suggestion_closed",
    });
    expect(isPlacementConflict(closed)).toBe(true);
    expect(conflictCause(closed)).toContain("already accepted or skipped");

    expect(LATE_PLACEMENT_NOTE).toContain("original timeline position");

    const msg = recoveryInstructions(
      person(),
      "https://share.example.test/rec/abc",
      NOW,
    );
    expect(msg).toContain("Hi Ava, your recording hasn't finished sending.");
    expect(
      recoveryInstructions(person({ held_takes: [0] }), "u", NOW).split(
        "\n",
      )[0],
    ).toBe("Hi Ava, your recording isn't saved in my project yet.");
    expect(msg).toContain("https://share.example.test/rec/abc");
    expect(msg).toContain("same browser");
    expect(msg).toContain("same device");
    expect(msg).toContain("keep the page open");
  });

  it("detects received and needs_attention transitions without double-firing on conflict resolution", () => {
    const before = [
      session("s1", {
        participants: [
          person({
            participant_id: "p_ava",
            display_name: "Ava",
            recovery_status: "sending",
            missing_takes: [0],
            landed_takes: [],
          }),
          person({
            participant_id: "p_ben",
            display_name: "Ben",
            recovery_status: "incomplete",
            missing_takes: [0],
            landed_takes: [],
          }),
          person({
            participant_id: "p_cal",
            display_name: "Cal",
            recovery_status: "needs_attention",
            land_failed_takes: [0],
            conflict_reason: "partial_already_placed",
          }),
        ],
      }),
    ];
    const after = [
      session("s1", {
        participants: [
          person({
            participant_id: "p_ava",
            display_name: "Ava",
            recovery_status: "received",
          }),
          person({
            participant_id: "p_ben",
            display_name: "Ben",
            recovery_status: "needs_attention",
            land_failed_takes: [0],
            conflict_reason: "partial_already_placed",
          }),
          person({
            participant_id: "p_cal",
            display_name: "Cal",
            recovery_status: "received",
          }),
        ],
      }),
    ];
    expect(recoveryEvents(before, after, [], [], NOW)).toEqual([
      {
        kind: "received",
        sessionId: "s1",
        participantId: "p_ava",
        name: "Ava",
        takesOnly: false,
      },
      {
        kind: "needs_attention",
        sessionId: "s1",
        participantId: "p_ben",
        name: "Ben",
      },
    ]);
    expect(receivedCopy("Ava")).toBe("Recording received from Ava.");
    expect(attentionCopy("Ben", false)).toBe(
      "Recording from Ben needs attention. Open Record to review it.",
    );
    expect(attentionCopy("Ben", true)).toBe(
      "Recording from Ben needs attention.",
    );
    expect(anyNeedsAttention(after, [], NOW)).toBe(true);
    expect(anyNeedsAttention([session("s2")], [], NOW)).toBe(false);
  });
});

describe("liveRoomToneAsks", () => {
  const live = (state: "open" | "ended", rt: "ask" | "sending") =>
    ({
      session_id: "s2",
      number: 2,
      planned_number: 2,
      name: null,
      state,
      target_kind: "end",
      takes: [],
      landed: false,
      ended_at: null,
      participants: [
        person({
          track_id: "t_ava",
          room_tone: { state: rt, track_id: "t_ava" },
        }),
      ],
    }) as RecordSessionSummary;

  it("lists a held ask on an open session only", () => {
    expect(liveRoomToneAsks([live("open", "ask")])).toHaveLength(1);
    expect(liveRoomToneAsks([live("open", "sending")])).toHaveLength(0);
    expect(liveRoomToneAsks([live("ended", "ask")])).toHaveLength(0);
  });

  it("says a held take arrived, and counts only the others as not received", () => {
    const held = (missing: number[], takes: number[]) =>
      person({
        recovery_status: "incomplete",
        landed_takes: [],
        missing_takes: missing,
        held_takes: takes,
        absent_takes: missing.filter((take) => !takes.includes(take)),
      });
    expect(recoveryDetail(held([0], [0]), NOW)).toBe(
      "1 take arrived but ShareCut hasn't finished adding it to the timeline.",
    );
    expect(recoveryDetail(held([0, 1], [0, 1]), NOW)).toBe(
      "2 takes arrived but ShareCut hasn't finished adding them to the timeline.",
    );
    expect(recoveryDetail(held([0, 1], [0]), NOW)).toBe(
      "1 take arrived but ShareCut hasn't finished adding it to the timeline. 1 take not received yet.",
    );
    expect(canOfferLink(held([0], [0]), NOW)).toBe(true);
    const attention = person({
      recovery_status: "needs_attention",
      land_failed_takes: [1],
    });
    expect(canOfferLink(attention, NOW)).toBe(false);
    expect(canOfferLink({ ...attention, held_takes: [0] }, NOW)).toBe(true);
  });
});

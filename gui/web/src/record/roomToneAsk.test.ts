import { describe, expect, it } from "vitest";
import { asksHost, sessionsOwingAudio } from "./recoveryModel";
import { roomToneAskCopy, roomToneAskOf, roomToneStateOf } from "./roomToneAsk";
import type { RecordSessionParticipant, RecordSessionSummary } from "./types";

const person = (
  roomTone: RecordSessionParticipant["room_tone"],
): RecordSessionParticipant => ({
  participant_id: "a",
  display_name: "Ava",
  role: "guest",
  track_id: "t1",
  recovery_status: "received",
  missing_takes: [],
  landed_takes: [0],
  land_failed_takes: [],
  conflict_reason: null,
  recovery_link: null,
  room_tone: roomTone,
});

const session = (p: RecordSessionParticipant): RecordSessionSummary => ({
  session_id: "s1",
  number: 1,
  planned_number: 1,
  name: null,
  state: "ended",
  target_kind: null,
  takes: [],
  participants: [p],
  landed: true,
  ended_at: null,
});

describe("room tone ask", () => {
  it("names the person and says the current room tone stays", () => {
    expect(roomToneAskCopy("Ava")).toBe(
      "Ava recorded new room tone in this session. Your current room tone stays until you choose.",
    );
    expect(
      roomToneAskOf("s1", person({ state: "ask", track_id: "t1" })),
    ).toEqual({
      trackId: "t1",
      sessionId: "s1",
      participantId: "a",
      text: roomToneAskCopy("Ava"),
    });
  });

  it("names the session when one is given", () => {
    expect(roomToneAskCopy("Ava", "Session 2")).toBe(
      "Ava recorded new room tone in Session 2. Your current room tone stays until you choose.",
    );
  });

  it("does not count an ask with no track as audio still owed", () => {
    expect(asksHost(person({ state: "ask", track_id: null }))).toBe(false);
    expect(
      sessionsOwingAudio([session(person({ state: "ask", track_id: null }))]),
    ).toHaveLength(0);
  });

  it("shows nothing for an ask without a track, or for another state", () => {
    expect(
      roomToneAskOf("s1", person({ state: "ask", track_id: null })),
    ).toBeNull();
    expect(
      roomToneAskOf("s1", person({ state: "kept", track_id: "t1" })),
    ).toBeNull();
  });

  it("treats a state this build does not know as no badge", () => {
    const unknown = {
      state: "later",
      track_id: "t1",
    } as unknown as RecordSessionParticipant["room_tone"];
    expect(roomToneStateOf(unknown)).toBeNull();
    expect(asksHost(person(unknown))).toBe(false);
    expect(roomToneStateOf({ state: "kept", track_id: null })).toBe("kept");
  });

  it("counts an ask as audio still owed so the feed keeps refreshing", () => {
    expect(
      sessionsOwingAudio([session(person({ state: "ask", track_id: "t1" }))]),
    ).toHaveLength(1);
    expect(
      sessionsOwingAudio([session(person({ state: "kept", track_id: "t1" }))]),
    ).toHaveLength(0);
  });
});

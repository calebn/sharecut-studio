import { describe, expect, it } from "vitest";
import type { useRecordSessions } from "../../edit/useRecordSessions";
import type { RecordSessionSummary } from "../../record";
import { sessionRoomToneBeds } from "./sessionRoomToneBeds";

type Sessions = ReturnType<typeof useRecordSessions>;

const states = ["saved", "sending", "failed", "ask", "kept"] as const;

const sessions = states.map(
  (state, i): RecordSessionSummary =>
    ({
      session_id: `s${i}`,
      name: null,
      planned_number: i + 1,
      participants: [
        {
          participant_id: "a",
          display_name: "Ava",
          room_tone: { state, track_id: "t1" },
        },
      ],
    }) as unknown as RecordSessionSummary,
);

describe("sessionRoomToneBeds", () => {
  it("labels each bed as current, not saved yet, waiting or kept", () => {
    const beds = sessionRoomToneBeds(sessions as Sessions, "t1");
    expect(beds.map((b) => b.label)).toEqual([
      "Session 1: Ava (current)",
      "Session 2: Ava (not saved yet)",
      "Session 3: Ava (not saved yet)",
      "Session 4: Ava (new, waiting for you)",
      "Session 5: Ava (kept)",
    ]);
  });

  it("gives only a waiting bed the ask text", () => {
    const beds = sessionRoomToneBeds(sessions as Sessions, "t1");
    expect(beds.filter((b) => b.askText).map((b) => b.sessionId)).toEqual([
      "s3",
    ]);
    expect(beds.find((b) => b.sessionId === "s3")?.askText).toBe(
      "Ava recorded new room tone in this session. Your current room tone stays until you choose.",
    );
  });

  it("adds no label for a state it does not know", () => {
    const odd = [
      {
        ...sessions[0],
        participants: [
          {
            participant_id: "a",
            display_name: "Ava",
            room_tone: { state: "later", track_id: "t1" },
          },
        ],
      },
    ] as unknown as Sessions;
    expect(sessionRoomToneBeds(odd, "t1")[0]?.label).toBe("Session 1: Ava");
  });
});

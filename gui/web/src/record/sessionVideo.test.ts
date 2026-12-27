import { describe, expect, it } from "vitest";
import type { SessionVideo } from "../types/api.generated";
import { endedSessionsToDisplay, sessionsOwingAudio } from "./recoveryModel";
import {
  recordedUntilLines,
  sessionOwesVideo,
  sessionVideoLines,
} from "./sessionVideo";
import type { RecordSessionSummary } from "./types";

const NOW = Date.parse("2026-12-24T12:00:00Z");

const video = (over: Partial<SessionVideo> = {}): SessionVideo => ({
  saved_sec: 0,
  arriving_sec: 0,
  not_agreed_sec: 0,
  unfinished_sec: 0,
  failed_sec: 0,
  held: [],
  ...over,
});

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
  participants: [
    {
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
      video: null,
    },
  ],
  landed: true,
  ended_at: "2026-12-01T12:00:00Z",
  ...over,
});

const gone = (over: Partial<SessionVideo>) => [
  {
    participant_id: "p_sam",
    display_name: "Sam",
    recorded_until: [],
    video: video(over),
  },
];

describe("sessionVideoLines", () => {
  it("says nothing without camera video", () => {
    expect(sessionVideoLines(null)).toEqual([]);
    expect(sessionVideoLines(undefined)).toEqual([]);
    expect(sessionVideoLines(video())).toEqual([]);
  });

  it("gives saved and coming video as lengths", () => {
    expect(sessionVideoLines(video({ saved_sec: 1440 }))).toEqual([
      "Camera video: 24:00 saved.",
    ]);
    expect(
      sessionVideoLines(video({ saved_sec: 3700, arriving_sec: 0.2 })),
    ).toEqual(["Camera video: 1:01:40 saved, 0:01 still to arrive."]);
  });

  it("says why video waits, one line a reason", () => {
    expect(
      sessionVideoLines(
        video({
          arriving_sec: 300,
          held: [
            { reason: "disk_full", sec: 60 },
            { reason: "waiting_audio", sec: 90 },
          ],
        }),
      ),
    ).toEqual([
      "Camera video: 5:00 still to arrive.",
      "1:00 of camera video waits for free space on this computer. Free some up and it continues by itself.",
      "1:30 of camera video goes on the timeline once their audio is there.",
    ]);
  });

  it("tells apart video dropped for consent, never sent and unusable", () => {
    expect(
      sessionVideoLines(
        video({ not_agreed_sec: 60, unfinished_sec: 120, failed_sec: 180 }),
      ),
    ).toEqual([
      "1:00 of camera video was not kept, because it includes time they had not agreed to be recorded.",
      "2:00 of camera video hasn't finished uploading.",
      "3:00 of camera video couldn't be added to the project.",
    ]);
  });

  it("speaks to the host about their own", () => {
    const held = [{ reason: "waiting_audio" as const, sec: 90 }];
    expect(
      sessionVideoLines(
        video({ held, not_agreed_sec: 60, unfinished_sec: 120 }),
        true,
      ),
    ).toEqual([
      "1:30 of camera video goes on the timeline once your audio is there.",
      "1:00 of camera video was not kept, because it includes time you had not agreed to be recorded.",
      "2:00 of camera video hasn't finished saving.",
    ]);
  });
});

describe("recordedUntilLines", () => {
  it("says how far into which take, and nothing for whole takes", () => {
    expect(recordedUntilLines(undefined)).toEqual([]);
    expect(
      recordedUntilLines([{ take_index: 1, recording_ms: 724_900 }]),
    ).toEqual(["Stopped being recorded 12:04 into take 2."]);
  });
});

describe("sessionOwesVideo", () => {
  const withAva = (over: Partial<SessionVideo>, state?: "open") => {
    const base = session("a", state ? { state } : {});
    return {
      ...base,
      participants: base.participants.map((person) => ({
        ...person,
        video: video(over),
      })),
    };
  };

  it("counts anyone's video that can still come in, once the session ended", () => {
    expect(sessionOwesVideo(session("a"))).toBe(false);
    expect(sessionOwesVideo(withAva({ arriving_sec: 5 }))).toBe(true);
    expect(sessionOwesVideo(withAva({ arriving_sec: 5 }, "open"))).toBe(false);
    expect(
      sessionOwesVideo(
        session("a", { removed_people: gone({ arriving_sec: 5 }) }),
      ),
    ).toBe(true);
    expect(sessionOwesVideo(withAva({ saved_sec: 5, not_agreed_sec: 5 }))).toBe(
      false,
    );
  });

  it("does not wait on video whose wait may never end", () => {
    const held = (reason: "disk_full" | "waiting_audio" | "probe_unreadable") =>
      sessionOwesVideo(withAva({ held: [{ reason, sec: 5 }] }));
    expect(held("disk_full")).toBe(true);
    expect(held("waiting_audio")).toBe(false);
    expect(held("probe_unreadable")).toBe(false);
  });

  it("keeps an older session on the stage without calling its audio missing", () => {
    const older = session("a", { removed_people: gone({ arriving_sec: 5 }) });
    const sessions = [older, session("b")];
    expect(sessionsOwingAudio(sessions)).toEqual([]);
    expect(endedSessionsToDisplay(sessions, true, NOW)).toEqual([older]);
    expect(
      endedSessionsToDisplay(sessions, false, NOW).map((s) => s.session_id),
    ).toEqual(["a", "b"]);
  });
});

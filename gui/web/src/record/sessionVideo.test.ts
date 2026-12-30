import { describe, expect, it } from "vitest";
import type { SessionVideo } from "../types/api.generated";
import { endedSessionsToDisplay, sessionsOwingAudio } from "./recoveryModel";
import {
  recordedUntilLines,
  sessionOwesVideo,
  sessionVideoLines,
  unusedVideoGroups,
} from "./sessionVideo";
import type { RecordSessionSummary } from "./types";

const NOW = Date.parse("2026-12-24T12:00:00Z");

const video = (over: Partial<SessionVideo> = {}): SessionVideo => ({
  saved_sec: 0,
  arriving_sec: 0,
  sending_sec: 0,
  refused: [],
  not_agreed_sec: 0,
  unfinished_sec: 0,
  failed_sec: 0,
  unused: [],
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
  it("says what a full disk protects while the room is open", () => {
    const video = {
      saved_sec: 0,
      arriving_sec: 0,
      sending_sec: 0,
      held: [{ reason: "disk_full" as const, sec: 720 }],
      not_agreed_sec: 0,
      unfinished_sec: 0,
      failed_sec: 0,
      refused: [],
      unused: [],
    };
    expect(sessionVideoLines(video, { live: true })).toEqual([
      "12:00 of camera video is waiting, to keep space free for your recording. Free up space and it continues by itself.",
    ]);
    expect(sessionVideoLines(video)).toEqual([
      "12:00 of camera video waits for free space on this computer. Free some up and it continues by itself.",
    ]);
  });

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

  it("never says the host's own is sent or arriving", () => {
    const own = video({ saved_sec: 60, arriving_sec: 120 });
    for (const live of [true, false]) {
      expect(sessionVideoLines(own, { own: true, live })).toEqual([
        "Camera video: 1:00 saved, 2:00 still to go on the timeline.",
      ]);
    }
  });

  it("speaks to the host about their own", () => {
    const held = [{ reason: "waiting_audio" as const, sec: 90 }];
    expect(
      sessionVideoLines(
        video({ held, not_agreed_sec: 60, unfinished_sec: 120 }),
        { own: true },
      ),
    ).toEqual([
      "1:30 of camera video goes on the timeline once your audio is there.",
      "1:00 of camera video was not kept, because it includes time you had not agreed to be recorded.",
      "2:00 of camera video hasn't finished saving.",
    ]);
  });
});

type Refused = SessionVideo["refused"][number];

const refused = (
  reason: Refused["reason"],
  may_arrive: boolean,
  takes = [1],
): Refused => ({ reason, sec: 724, takes, may_arrive });

const RETRIES = "It can still arrive while they stay in the room.";
const KEEPS =
  "If it is still on their device, they can save a copy and send it to you.";

describe("refused camera video", () => {
  it.each([
    [
      "host_away",
      "Some camera video hasn't arrived, because your page wasn't in the live room to take it.",
    ],
    [
      "store_unreachable",
      "Some camera video hasn't arrived, because sending it didn't work.",
    ],
    [
      "session_full",
      "12:04 of camera video hasn't arrived, because it went over a video limit for this session.",
    ],
    [
      "too_large",
      "12:04 of camera video hasn't arrived, because the file is too large.",
    ],
    ["rejected", "This computer couldn't accept 12:04 of camera video."],
  ] as const)(
    "says why for %s, with no length where it would be false",
    (reason, line) => {
      expect(
        sessionVideoLines(video({ refused: [refused(reason, false)] })),
      ).toEqual([line, KEEPS]);
    },
  );

  it("names the takes when the session has several", () => {
    const one = video({ refused: [refused("too_large", false)] });
    expect(sessionVideoLines(one, { takes: 2 })[0]).toBe(
      "12:04 of camera video from take 2 hasn't arrived, because the file is too large.",
    );
    const two = video({ refused: [refused("rejected", false, [0, 2])] });
    expect(sessionVideoLines(two, { takes: 3 })[0]).toBe(
      "This computer couldn't accept 12:04 of camera video from takes 1 and 3.",
    );
  });

  it("says once what may still happen, after the lines it is about", () => {
    const lines = sessionVideoLines(
      video({
        refused: [
          refused("host_away", true),
          refused("store_unreachable", true),
          refused("rejected", false),
          refused("too_large", false),
        ],
      }),
    );
    expect(lines.map((line) => line.slice(0, 20))).toEqual([
      "Some camera video ha",
      "Some camera video ha",
      "It can still arrive ",
      "This computer couldn",
      "12:04 of camera vide",
      "If it is still on th",
    ]);
    expect(lines[2]).toBe(RETRIES);
    expect(lines[5]).toBe(KEEPS);
  });

  it("does not say a removed person stays in the room", () => {
    const lines = sessionVideoLines(
      video({ refused: [refused("store_unreachable", true)] }),
      { live: true, removed: true },
    );
    expect(lines.at(-1)).toBe(
      "It may still arrive while their page and this room stay open.",
    );
  });

  it("says it can still arrive only when it can", () => {
    expect(
      sessionVideoLines(video({ refused: [refused("host_away", true)] })),
    ).toEqual([expect.stringContaining("live room"), RETRIES]);
    expect(
      sessionVideoLines(video({ refused: [refused("host_away", false)] })).join(
        " ",
      ),
    ).not.toMatch(/can still arrive|between takes|room open/i);
  });
});

describe("camera video while the room is open", () => {
  it("splits what is coming into sent and still to send, leaving out zeros", () => {
    const coming = video({
      saved_sec: 480,
      arriving_sec: 1020,
      sending_sec: 300,
    });
    expect(sessionVideoLines(coming, { live: true })).toEqual([
      "Camera video: 8:00 saved, 12:00 sent, 5:00 still to send.",
    ]);
    expect(
      sessionVideoLines(video({ arriving_sec: 60, sending_sec: 60 }), {
        live: true,
      }),
    ).toEqual(["Camera video: 1:00 still to send."]);
    expect(sessionVideoLines(coming)).toEqual([
      "Camera video: 8:00 saved, 17:00 still to arrive.",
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

describe("video the project does not use", () => {
  const one = (
    kind: SessionVideo["unused"][number]["kind"],
    segment_index: number,
  ): SessionVideo["unused"][number] => ({
    kind,
    take_index: 0,
    segment_index,
    sec: 60,
    size_bytes: 100,
    file: `media/video_segments/s/p/take-0-seg-${segment_index}-0.mp4`,
  });

  it("says one line a kind, with that kind's length, size and segments", () => {
    const held = video({
      unused: [one("damaged", 2), one("not_added", 0), one("not_added", 1)],
    });
    expect(sessionVideoLines(held)).toEqual([
      "2:00 of camera video is saved on this computer but isn't on the timeline.",
      "A damaged copy of 1:00 of camera video is still on this computer. It doesn't match what they sent, so it isn't used.",
    ]);
    expect(unusedVideoGroups(held)[0]).toMatchObject({
      sizeBytes: 200,
      segments: [
        { take_index: 0, segment_index: 0 },
        { take_index: 0, segment_index: 1 },
      ],
    });
  });

  it("says whose recording the host's own damaged or unreadable video is", () => {
    const held = video({
      unused: [one("damaged", 0), one("unreadable", 1)],
    });
    expect(sessionVideoLines(held, { own: true })).toEqual([
      "A damaged copy of 1:00 of camera video is still on this computer. It doesn't match what was recorded, so it isn't used.",
      "1:00 of camera video can't be read as video, so it wasn't added. The file is still on this computer.",
    ]);
    expect(unusedVideoGroups(held, { own: true })[0]?.line).toBe(
      sessionVideoLines(held, { own: true })[0],
    );
  });

  it("names a discarded take", () => {
    expect(sessionVideoLines(video({ unused: [one("discarded", 0)] }))).toEqual(
      ["1:00 of camera video from a discarded take is still on this computer."],
    );
  });
});

import { describe, expect, it } from "vitest";
import type { SessionVideo } from "../types/api.generated";
import { endedSessionsToDisplay } from "./recoveryModel";
import { sessionOwesVideo } from "./sessionVideo";
import type { RecordSessionSummary } from "./types";
import { sessionLostVideo, videoLoss } from "./videoLoss";

const NOW = Date.parse("2026-12-24T12:00:00Z");

const video = (over: Partial<SessionVideo> = {}): SessionVideo => ({
  saved_sec: 0,
  arriving_sec: 0,
  sending_sec: 0,
  held: [],
  not_agreed_sec: 0,
  unfinished_sec: 0,
  failed_sec: 0,
  unused: [],
  refused: [],
  ...over,
});

const session = (
  id: string,
  over: Partial<SessionVideo> | null = null,
  state: "open" | "ended" = "ended",
): RecordSessionSummary => ({
  session_id: id,
  number: 1,
  planned_number: 1,
  name: null,
  state,
  target_kind: "end",
  takes: [{ take_index: 0, recording_ms: 60_000 }],
  participants: [],
  removed_people: over
    ? [
        {
          participant_id: "p_sam",
          display_name: "Sam",
          recorded_until: [],
          video: video(over),
        },
      ]
    : [],
  landed: true,
  ended_at: "2026-12-01T12:00:00Z",
});

const refused = {
  refused: [
    {
      reason: "too_large" as const,
      sec: 30,
      takes: [0],
      may_arrive: false,
    },
  ],
};

describe("videoLoss", () => {
  it.each([
    ["refused", refused],
    ["failed", { failed_sec: 30 }],
    ["unfinished", { unfinished_sec: 30 }],
    ["waiting for audio", { held: [{ reason: "waiting_audio", sec: 30 }] }],
    ["unreadable", { held: [{ reason: "probe_unreadable", sec: 30 }] }],
  ] as const)("keeps a card for %s video", (_why, over) => {
    const ended = session("a", over as Partial<SessionVideo>);
    expect(sessionLostVideo(ended)).toBe(true);
    expect(sessionOwesVideo(ended)).toBe(false);
    expect(endedSessionsToDisplay([ended, session("b")], true, NOW)).toEqual([
      ended,
    ]);
  });

  it("keeps none for video that was not agreed to, is saved, or is in an open room", () => {
    expect(
      sessionLostVideo(session("a", { not_agreed_sec: 30, saved_sec: 5 })),
    ).toBe(false);
    expect(sessionLostVideo(session("a", refused, "open"))).toBe(false);
  });

  it("stays dismissed until an amount grows by more than a second", () => {
    const seen = { a: videoLoss(session("a", { failed_sec: 30 })) };
    expect(sessionLostVideo(session("a", { failed_sec: 31 }), seen)).toBe(
      false,
    );
    expect(sessionLostVideo(session("a", { failed_sec: 31.5 }), seen)).toBe(
      true,
    );
    expect(
      sessionLostVideo(session("a", { failed_sec: 30, ...refused }), seen),
    ).toBe(true);
  });
});

it("counts video the project does not use, by kind", () => {
  const unused = [
    {
      kind: "not_added" as const,
      take_index: 0,
      segment_index: 0,
      sec: 60,
      size_bytes: 1,
      file: "a.mp4",
    },
  ];
  expect(videoLoss(session("a", { unused }))).toEqual({
    "unused:not_added": 60,
  });
});

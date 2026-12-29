import { describe, expect, it } from "vitest";
import type { SessionVideo } from "../types/api.generated";
import { liveVideo } from "./liveVideo";
import type { RecordSessionSummary } from "./types";

const room = (kind: "discarded" | "damaged" | "not_added") => {
  const video: SessionVideo = {
    saved_sec: 0,
    arriving_sec: 0,
    sending_sec: 0,
    failed_sec: 0,
    unfinished_sec: 0,
    not_agreed_sec: 0,
    held: [],
    refused: [],
    unused: [
      {
        take_index: 0,
        segment_index: 0,
        kind,
        sec: 12,
        size_bytes: 1,
        file: "a",
      },
    ],
  };
  return {
    session_id: "s",
    takes: [],
    video_status: "ok",
    participants: [
      { participant_id: "p_a", display_name: "Ava", role: "guest", video },
    ],
  } as unknown as RecordSessionSummary;
};

describe("liveVideo with video the project does not use", () => {
  it.each(["damaged", "not_added"] as const)("asks to check %s video", (k) => {
    expect(liveVideo(room(k))).toMatchObject({
      headline: "Check Ava's video",
      attention: true,
    });
  });

  it("says a discarded take's video was sent, without asking to check", () => {
    expect(liveVideo(room("discarded"))).toMatchObject({
      headline: "Some sent by Ava",
      attention: false,
    });
  });
});

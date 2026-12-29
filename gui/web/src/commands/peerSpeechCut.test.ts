import { describe, expect, it } from "vitest";
import type { AppliedEditRecord } from "../types/project";
import { peerSpeechCutLine } from "./peerSpeechCut";

function record(
  id: string,
  params: Record<string, unknown>,
): AppliedEditRecord {
  return {
    id,
    applied_at: "",
    operation: "edit_selected_range",
    track_ids: ["host", "guest"],
    timeline_start: 1,
    timeline_end: 2,
    source_start: null,
    source_end: null,
    reason: null,
    params,
    restore: { state: "ready" },
  } as AppliedEditRecord;
}

const guestSpeech = {
  tracks: [
    {
      track_id: "guest",
      speaker: "Guest",
      words: [
        { text: "yes", timeline_start: 1.1, timeline_end: 1.2 },
        { text: "right", timeline_start: 1.3, timeline_end: 1.4 },
      ],
    },
  ],
};

describe("peerSpeechCutLine", () => {
  it("names the other speaker's words once per word, however many spans repeat them", () => {
    const params = { mode: "ripple", cut_speech: guestSpeech };
    expect(
      peerSpeechCutLine([record("a", params), record("b", params)], new Set()),
    ).toBe("Also cut 2 words from Guest");
  });

  it("leaves out a speaker whose words were picked for the cut", () => {
    const params = { mode: "ripple", cut_speech: guestSpeech };
    expect(
      peerSpeechCutLine([record("a", params)], new Set(), ["host", "guest"]),
    ).toBeNull();
  });

  it("ignores records that were already there and cuts that took no one else's words", () => {
    const params = { mode: "ripple", cut_speech: guestSpeech };
    expect(
      peerSpeechCutLine([record("old", params)], new Set(["old"])),
    ).toBeNull();
    expect(
      peerSpeechCutLine([record("new", { mode: "ripple" })], new Set()),
    ).toBeNull();
  });
});

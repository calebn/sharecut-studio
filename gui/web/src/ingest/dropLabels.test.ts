import { afterEach, describe, expect, it } from "vitest";
import {
  fileCountFromDataTransfer,
  isAudioIngestFile,
  isOtherAudioFile,
  isVideoFile,
  laneDropLabel,
  newTracksDropLabel,
  trackHasMedia,
} from "./dropLabels";

describe("dropLabels", () => {
  afterEach(() => {
    window.localStorage.clear();
  });
  it("labels replace vs add for a single file", () => {
    expect(
      laneDropLabel({ trackLabel: "guest", replacing: true, fileCount: 1 }),
    ).toBe("Replace guest");
    expect(
      laneDropLabel({ trackLabel: "guest", replacing: false, fileCount: 1 }),
    ).toBe("Add to guest");
  });

  it("mentions spill to new tracks for multi-file lane drops", () => {
    expect(
      laneDropLabel({ trackLabel: "guest", replacing: true, fileCount: 3 }),
    ).toBe("1 replaces guest · 2 new tracks");
  });

  it("labels new-track drop targets", () => {
    expect(newTracksDropLabel(1)).toBe("Create new track");
    expect(newTracksDropLabel(2)).toBe("Create 2 new tracks");
  });

  it("counts file items from a DataTransfer", () => {
    expect(fileCountFromDataTransfer(null)).toBe(0);
    expect(fileCountFromDataTransfer({ items: [] as never })).toBe(0);
    const items = [
      { kind: "file" },
      { kind: "string" },
      { kind: "file" },
    ] as unknown as DataTransferItemList;
    expect(fileCountFromDataTransfer({ items })).toBe(2);
  });

  it("detects media from path or clips", () => {
    expect(trackHasMedia({ mediaPath: null, clipCount: 0 })).toBe(false);
    expect(trackHasMedia({ mediaPath: "raw/a.wav", clipCount: 0 })).toBe(true);
    expect(trackHasMedia({ mediaPath: null, clipCount: 1 })).toBe(true);
  });

  it("goes by the ending the host goes by, not by the type", () => {
    expect(isAudioIngestFile({ name: "x.bin", type: "audio/wav" })).toBe(false);
    expect(isAudioIngestFile({ name: "PTT.opus", type: "" })).toBe(true);
    expect(isAudioIngestFile({ name: "memo.AAC", type: "" })).toBe(true);
    for (const other of [
      { name: "memo.amr", type: "" },
      { name: "voice.wma", type: "audio/x-ms-wma" },
      { name: "x.bin", type: "audio/x-new" },
      { name: "note.webm", type: "audio/webm" },
    ]) {
      expect(isAudioIngestFile(other)).toBe(false);
      expect(isOtherAudioFile(other)).toBe(true);
    }
    expect(isOtherAudioFile({ name: "take.wav", type: "audio/wav" })).toBe(
      false,
    );
    expect(isOtherAudioFile({ name: "notes.txt", type: "" })).toBe(false);
    expect(isAudioIngestFile({ name: "take.wav", type: "" })).toBe(true);
    expect(
      isAudioIngestFile({
        name: "take.aiff",
        type: "application/octet-stream",
      }),
    ).toBe(true);
    expect(isVideoFile({ name: "Ava.MKV", type: "" })).toBe(true);
    expect(isVideoFile({ name: "Ava", type: "video/quicktime" })).toBe(true);
    // Some systems call an audio-only file a video.
    expect(isVideoFile({ name: "take.m4a", type: "video/mp4" })).toBe(false);
    expect(isVideoFile({ name: "notes.txt", type: "" })).toBe(false);
    expect(isAudioIngestFile({ name: "notes.txt", type: "" })).toBe(false);
  });
});

import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { SRC_ROOT, srcRelative, walkTsFiles } from "../test/sourceFiles";
import { isStoryOrTestFile } from "../test/storyGovernance";
import { TOAST_COPY, toastCopy } from "./toastCatalog";

describe("toastCatalog", () => {
  it("resolves static copy entries verbatim", () => {
    expect(toastCopy("feedback.undoExpired")).toBe("Too late to undo.");
    expect(toastCopy("playback.pausedEpisodeChanged")).toBe(
      "Playback paused because the episode changed.",
    );
    expect(toastCopy("trackMeta.queued")).toBe(
      "Track metadata change queued. Still sending.",
    );
    expect(toastCopy("prepare.dropNonAudioOnCard")).toBe(
      "Only audio files can replace a track.",
    );
  });

  it("formats parameterized builders with exact spacing and punctuation", () => {
    expect(toastCopy("library.preparingExport", "Interview Kit")).toBe(
      "Preparing Interview Kit to export…",
    );
    expect(toastCopy("ingest.importing", 1)).toBe("Importing 1 file…");
    expect(toastCopy("ingest.importing", 3, " — note")).toBe(
      "Importing 3 files… — note",
    );
    expect(toastCopy("ingest.importedTrack", false, "Host", "0:42")).toBe(
      "Added Host · 0:42",
    );
    expect(
      toastCopy("ingest.importedTrack", true, "Guest", null, " — skipped"),
    ).toBe("Replaced Guest — skipped");
    expect(toastCopy("ingest.notAudio", 1, "notes.txt")).toBe(
      "notes.txt is not an audio file. WAV, MP3, M4A, FLAC, AIFF and OGG work.",
    );
    expect(toastCopy("ingest.notAudio", 2)).toBe(
      "2 of those files are not audio. WAV, MP3, M4A, FLAC, AIFF and OGG work.",
    );
    expect(toastCopy("feedback.undoFailed", "Server offline")).toBe(
      "Undo failed: Server offline",
    );
    expect(toastCopy("feedback.undoFailed", "Server offline", 2, 5)).toBe(
      "Undo failed after 2 of 5: Server offline",
    );
    expect(toastCopy("feedback.undoPartialStale", 1, 3)).toBe(
      "Undid 1 of 3. Can't undo the rest: the project changed since.",
    );
    expect(toastCopy("models.removeFailed", "Whisper", "Locked")).toBe(
      "Couldn't remove Whisper. Locked",
    );
    expect(toastCopy("action.failed", "Delete", "Network timeout")).toBe(
      "Delete failed: Network timeout",
    );
    expect(toastCopy("chapters.adding", 12.34)).toBe(
      "Adding chapter at 12.3s…",
    );
    expect(toastCopy("chapters.added", 0)).toBe("Chapter added at 0.0s");
    expect(toastCopy("edit.clipsDeleted", false, 1)).toBe("Deleted clip");
    expect(toastCopy("edit.clipsDeleted", true, 3)).toBe(
      "Ripple deleted 3 clips",
    );
    expect(toastCopy("edit.pasted")).toBe("Pasted at playhead (same track)");
    expect(toastCopy("edit.pasted", "0:42")).toBe(
      "Pasted at 0:42 (same track)",
    );
    expect(toastCopy("edit.seamRestored", 0, 1)).toBe("Restored cut");
    expect(toastCopy("edit.seamRestored", 2.44, 3)).toBe(
      "Restored 2.4 s on 3 tracks",
    );
    expect(toastCopy("host.recordRoomCreated", true)).toBe(
      "Record room created and guest link copied",
    );
    expect(toastCopy("host.recordRoomCreated", false, "Mic muted.")).toBe(
      "Record room created. Mic muted.",
    );
    expect(toastCopy("host.landedClips", 2)).toBe(
      "Landed 2 clip(s) on the timeline",
    );
    expect(toastCopy("range.roomToneFilled", 1)).toBe(
      "Filled room tone in 1 place. Use Undo to restore it.",
    );
    expect(
      toastCopy("range.roomToneFilled", 2, {
        skipped: ["Track A"],
      }),
    ).toBe(
      "Filled room tone in 2 places. Not everywhere: Track A. Undo restores the last one.",
    );
    expect(
      toastCopy("range.roomToneFilled", 2, {
        stopped: "Offline",
        queued: 1,
      }),
    ).toBe(
      "Filled room tone in 2 places. Then it stopped: Offline. Undo restores the last one.",
    );
    expect(toastCopy("range.roomToneFilled", 1, { queued: 2 })).toBe(
      "Filled room tone in 1 place. 2 more queued until you reconnect. Use Undo to restore it.",
    );
    expect(toastCopy("transcript.ignored", true)).toBe("Ignored selection");
    expect(toastCopy("transcript.ignored", false, " (text not verified)")).toBe(
      "Restored selection (text not verified)",
    );
    expect(toastCopy("view.scriptFocus", true)).toBe("Script focus on");
    expect(toastCopy("view.scriptVisibility", false)).toBe("Script hidden");
    expect(toastCopy("view.trackHeight", 88)).toBe("Track height 88 px");
    expect(toastCopy("view.trackHeightMode", true)).toBe(
      "Tracks fit window height",
    );
  });

  it("keeps every static TOAST_COPY entry non-empty and trimmed", () => {
    for (const [key, entry] of Object.entries(TOAST_COPY)) {
      if (typeof entry !== "string") continue;
      expect(entry.length, `${key} must be non-empty`).toBeGreaterThan(0);
      expect(entry.trim(), `${key} must be trimmed`).toBe(entry);
    }
  });

  it("uses every TOAST_COPY key in production source", () => {
    const prodSources = walkTsFiles(SRC_ROOT)
      .filter((file) => {
        const rel = srcRelative(file);
        return (
          !isStoryOrTestFile(rel) &&
          !/\.spec\.[jt]sx?$/.test(rel) &&
          !/\.generated\.[jt]sx?$/.test(rel) &&
          rel !== "utils/toastCatalog.ts"
        );
      })
      .map((file) => readFileSync(file, "utf8"))
      .join("\n");

    const unused = Object.keys(TOAST_COPY).filter(
      (key) =>
        !prodSources.includes(`"${key}"`) && !prodSources.includes(`'${key}'`),
    );
    expect(unused).toEqual([]);
  });
});

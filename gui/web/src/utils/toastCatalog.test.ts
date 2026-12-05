import { describe, expect, it } from "vitest";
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
  });

  it("keeps every static TOAST_COPY entry non-empty and trimmed", () => {
    for (const [key, entry] of Object.entries(TOAST_COPY)) {
      if (typeof entry !== "string") continue;
      expect(entry.length, `${key} must be non-empty`).toBeGreaterThan(0);
      expect(entry.trim(), `${key} must be trimmed`).toBe(entry);
    }
  });
});

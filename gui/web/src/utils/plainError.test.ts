import { afterEach, describe, expect, it } from "vitest";
import { errorMessage } from "./apiError";
import { plainError } from "./plainError";

const NEXT = "Try again, or report a problem from Commands and shortcuts.";
const GUEST_NEXT = "Try again in a moment.";

it.each([
  // Internals go; the first sentence's lead stays, with the next step.
  [
    "Refresh failed: set PODCAST_MCP_FFMPEG and PODCAST_MCP_FFPROBE to its bin executables.",
    `Refresh failed. ${NEXT}`,
  ],
  [
    "Open failed: /home/ben/episodes/ep1/project.json is unreadable",
    `Open failed. ${NEXT}`,
  ],
  ["PODCAST_MCP_FFMPEG is not set", `That didn't go through. ${NEXT}`],
  ["Export failed. See log: C:\\Users\\a\\x.wav", `Export failed. ${NEXT}`],
  ["Restore failed: bleed_restore_changed", `Restore failed. ${NEXT}`],
  [
    "Render failed: 3fa8f64-5717-4562-b3fc-2c963f66afa6",
    "Render failed: 3fa8f64-5717-4562-b3fc-2c963f66afa6",
  ],
  [
    "Render failed: 3fa85f64-5717-4562-b3fc-2c963f66afa6 not found",
    `Render failed. ${NEXT}`,
  ],
  [
    "Traceback (most recent call last): boom",
    `That didn't go through. ${NEXT}`,
  ],
  ["internal error", `That didn't go through. ${NEXT}`],
  ["Save failed: internal error", `Save failed. ${NEXT}`],
  ["Request failed (502)", `That didn't go through. ${NEXT}`],
  [
    "Host offline. Ask them to run podcast tunnel.",
    `That didn't go through. ${NEXT}`,
  ],
  ["Something went wrong", `That didn't go through. ${NEXT}`],
  // A lone path becomes "the file", and later sentences stay.
  [
    "Could not read C:\\Users\\a\\Documents\\ep1.wav. Check the file is not open elsewhere.",
    "Could not read the file. Check the file is not open elsewhere.",
  ],
  [
    "Could not read /home/ben/episodes/ep1.wav. Check the file is not open elsewhere.",
    "Could not read the file. Check the file is not open elsewhere.",
  ],
  [
    "Import failed. PODCAST_MCP_FFMPEG is missing. Install FFmpeg and retry.",
    "Import failed. Install FFmpeg and retry.",
  ],
  ["Could not open /Users/bob/ep1/mix.wav", `Could not open the file. ${NEXT}`],
  ["Could not open ~/Podcasts/out.mp3", `Could not open the file. ${NEXT}`],
  [
    "Could not open ./relative/path/file.json",
    `Could not open the file. ${NEXT}`,
  ],
  // Ordinary words with slashes, acronyms and dates are not internals.
  ["Choose stereo/mono/dual first", "Choose stereo/mono/dual first"],
  ["Use WAV/AIFF/FLAC for export", "Use WAV/AIFF/FLAC for export"],
  ["Recorded on 12/03/2026", "Recorded on 12/03/2026"],
  ["MPEG layer 3 is not supported", "MPEG layer 3 is not supported"],
  ["ASIO and WASAPI are not available", "ASIO and WASAPI are not available"],
  ["FFMPEG is too old", "FFMPEG is too old"],
  ["Check failed: LUFS is out of range", "Check failed: LUFS is out of range"],
  ["Delete failed: Unknown clip", "Delete failed: Unknown clip"],
  [
    "Import failed: the file is not audio",
    "Import failed: the file is not audio",
  ],
  ["Reorder failed: track is locked.", "Reorder failed: track is locked."],
  [
    "Can't undo: the project changed since.",
    "Can't undo: the project changed since.",
  ],
  ["Status request failed", "Status request failed"],
  ["Origin range request failed", "Origin range request failed"],
])("%s", (message, shown) => {
  expect(plainError(message)).toBe(shown);
});

it("keeps the cause of a sentence that also names its machine code", () => {
  expect(
    plainError(
      "Could not fetch from your bucket: the copy is gone from the bucket (missing_remote). Try again.",
    ),
  ).toBe(
    "Could not fetch from your bucket: the copy is gone from the bucket. Try again.",
  );
});

it("omits host-only report-a-problem advice when guest is true", () => {
  const scrubbed = plainError("Could not open /Users/bob/ep1/mix.wav", {
    guest: true,
  });
  expect(scrubbed).toBe(`Could not open the file. ${GUEST_NEXT}`);
  expect(scrubbed).not.toMatch(/report a problem/i);
  expect(plainError("internal error", { guest: true })).toBe(
    `That didn't go through. ${GUEST_NEXT}`,
  );
  expect(plainError("Request failed (503)", { guest: true })).toBe(
    `That didn't go through. ${GUEST_NEXT}`,
  );
});

describe("the next step, by who has the page open", () => {
  afterEach(() => window.history.replaceState({}, "", "/"));

  it.each([
    ["/r/tok", GUEST_NEXT],
    ["/?review=tok", GUEST_NEXT],
    ["/rec/tok", GUEST_NEXT],
    ["/?project=share%3Atok", GUEST_NEXT],
    ["/?project=%2Fep1", NEXT],
    ["/", NEXT],
  ])("%s", (address, next) => {
    window.history.replaceState({}, "", address);
    expect(errorMessage(new Error("internal error"))).toBe(
      `That didn't go through. ${next}`,
    );
  });
});

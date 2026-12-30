import { describe, expect, it } from "vitest";
import {
  AUDIO_ENGINE_LOAD_FAILED,
  AUDIO_ENGINE_STOPPED,
  AUDIO_ENGINE_UNSUPPORTED,
  AUDIO_WAITING_BUSY,
  AUDIO_WAITING_DEVICE,
  AUDIO_WAITING_HOST,
  AUDIO_WAITING_PAUSED,
  AUDIO_WAITING_SERVER,
  AUDIO_WAITING_SLOW,
  audioErrorLabel,
  audioErrorSentence,
  NO_PREVIEW_ERROR,
  noPreviewReason,
  PLAYBACK_AUDIO_UNAVAILABLE,
  PLAYBACK_TRACK_MISMATCH,
  RELEASED_AUDIO_ASK_HOST,
  RELEASED_AUDIO_FETCH_CANCELLED,
  RELEASED_AUDIO_PRESS_PLAY,
  transportUnavailableMessage,
} from "./audioErrorLabel";

describe("audioErrorLabel", () => {
  it("names the known transport audio problems", () => {
    expect(audioErrorLabel("Reconnect for audio")).toBe("Reconnect for audio");
    expect(audioErrorLabel("Failed to load audio (mix)")).toBe(
      "Audio failed to load",
    );
    expect(
      audioErrorLabel("Browser blocked autoplay. Click Play in the transport"),
    ).toBe("Tap Play to start");
  });

  it.each([
    [AUDIO_WAITING_HOST, "Host's computer is asleep"],
    [AUDIO_WAITING_PAUSED, "Link paused for now"],
    [AUDIO_WAITING_DEVICE, "You're offline"],
    [AUDIO_WAITING_SERVER, "Can't reach the server"],
    [AUDIO_WAITING_BUSY, "Link is busy"],
    [AUDIO_WAITING_SLOW, "Host is busy"],
  ])("has a short label for the waiting message %s", (message, label) => {
    expect(audioErrorLabel(message)).toBe(label);
    expect(audioErrorSentence(message)).toBe(message);
  });

  it("labels each engine failure by what the listener can do", () => {
    expect(audioErrorLabel(AUDIO_ENGINE_UNSUPPORTED)).toBe(
      "Browser can't play audio",
    );
    expect(audioErrorLabel(AUDIO_ENGINE_LOAD_FAILED)).toBe(
      "Audio didn't start",
    );
    expect(audioErrorLabel(AUDIO_ENGINE_STOPPED)).toBe("Audio stopped");
    expect(audioErrorLabel(PLAYBACK_AUDIO_UNAVAILABLE)).toBe(
      "Audio isn't ready",
    );
    expect(audioErrorSentence(PLAYBACK_AUDIO_UNAVAILABLE)).toBe(
      PLAYBACK_AUDIO_UNAVAILABLE,
    );
    expect(audioErrorLabel(PLAYBACK_TRACK_MISMATCH)).toBe(
      "Reload to refresh audio",
    );
    expect(audioErrorSentence(PLAYBACK_TRACK_MISMATCH)).toBe(
      PLAYBACK_TRACK_MISMATCH,
    );
  });

  it("maps every transport unavailable reason to its copy", () => {
    const copy = (reason: string) => transportUnavailableMessage({ reason });
    expect(copy("unsupported")).toBe(AUDIO_ENGINE_UNSUPPORTED);
    expect(copy("node-construct-failed")).toBe(AUDIO_ENGINE_UNSUPPORTED);
    expect(copy("module-load-failed")).toBe(AUDIO_ENGINE_LOAD_FAILED);
    expect(copy("processor-error")).toBe(AUDIO_ENGINE_STOPPED);
    expect(copy("processor-fault")).toBe(AUDIO_ENGINE_STOPPED);
  });

  it("falls back to a readable generic label", () => {
    expect(audioErrorLabel("The operation was aborted.")).toBe("Audio error");
  });
});

describe("noPreviewReason", () => {
  it("says Full mix is silent, and who can fix it", () => {
    expect(NO_PREVIEW_ERROR).toBe("No mix yet");
    expect(noPreviewReason(true)).toBe(
      "Full mix is silent until you refresh the mix.",
    );
    expect(noPreviewReason(false)).toBe(
      "Full mix is silent until the host refreshes the mix.",
    );
  });
});

it("puts the guest's next step for a freed recording on the pill", () => {
  expect(audioErrorLabel(RELEASED_AUDIO_PRESS_PLAY)).toBe(
    "Press Play to fetch audio",
  );
  expect(audioErrorLabel(RELEASED_AUDIO_ASK_HOST)).toBe(
    "Ask the host to restore audio",
  );
  expect(audioErrorLabel(RELEASED_AUDIO_FETCH_CANCELLED)).toBe(
    "Fetch cancelled: press Play",
  );
  expect(audioErrorSentence(RELEASED_AUDIO_FETCH_CANCELLED)).toBe(
    RELEASED_AUDIO_FETCH_CANCELLED,
  );
});

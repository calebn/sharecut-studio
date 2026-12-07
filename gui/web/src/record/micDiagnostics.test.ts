import { afterEach, describe, expect, it, vi } from "vitest";
import {
  logMicEvent,
  markRoomToneStopped,
  micLogEntries,
  resetMicLogForTest,
} from "./micDiagnostics";

afterEach(() => {
  vi.useRealTimers();
  resetMicLogForTest();
});

describe("micDiagnostics", () => {
  it("keeps the newest 100 entries", () => {
    for (let i = 0; i < 130; i++) {
      logMicEvent({ event: "ctx-open", subscribers: i });
    }
    const entries = micLogEntries();
    expect(entries).toHaveLength(100);
    expect(entries[0]?.subscribers).toBe(30);
    expect(entries[99]?.subscribers).toBe(129);
  });

  it("records the track state and omits fields it was not given", () => {
    logMicEvent({
      event: "track-mute",
      track: { readyState: "live", muted: true },
    });
    logMicEvent({ event: "reacquire-failed", error: "NotAllowedError" });
    expect(micLogEntries()).toEqual([
      expect.objectContaining({
        event: "track-mute",
        track: "live",
        muted: true,
      }),
      expect.objectContaining({
        event: "reacquire-failed",
        track: null,
        muted: null,
        error: "NotAllowedError",
      }),
    ]);
    expect(micLogEntries()[0]).not.toHaveProperty("ctx");
  });

  it("stamps track-ended with the ms since room tone stopped, under 2000", () => {
    vi.useFakeTimers();
    vi.setSystemTime(0);
    vi.spyOn(performance, "now").mockReturnValue(10_000);
    markRoomToneStopped();
    vi.mocked(performance.now).mockReturnValue(10_450);
    logMicEvent({
      event: "track-ended",
      track: { readyState: "ended", muted: false },
    });
    vi.mocked(performance.now).mockReturnValue(12_500);
    logMicEvent({
      event: "track-ended",
      track: { readyState: "ended", muted: false },
    });
    const [near, far] = micLogEntries();
    expect(near?.msSinceToneStop).toBe(450);
    expect(far).not.toHaveProperty("msSinceToneStop");
    vi.restoreAllMocks();
  });

  it("exposes a read-only copy on window", () => {
    logMicEvent({ event: "ctx-close", ctx: "closed" });
    const log = window.__SHARECUT_MIC_LOG;
    expect(log).toHaveLength(1);
    (log as unknown as unknown[]).pop();
    expect(window.__SHARECUT_MIC_LOG).toHaveLength(1);
  });
});

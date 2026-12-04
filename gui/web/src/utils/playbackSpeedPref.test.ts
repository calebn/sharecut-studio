import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  formatPlaybackSpeed,
  nextPlaybackSpeed,
  onPlaybackSpeedPrefChange,
  PLAYBACK_SPEED_STORAGE_KEY,
  PLAYBACK_SPEEDS,
  readPlaybackSpeedPref,
  readStoredPlaybackSpeed,
  resetPlaybackSpeedPrefStateForTests,
  writePlaybackSpeedPref,
} from "./playbackSpeedPref";

beforeEach(() => {
  resetPlaybackSpeedPrefStateForTests();
  localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  resetPlaybackSpeedPrefStateForTests();
  localStorage.clear();
});

describe("playback speed preference", () => {
  it("offers four presets", () => {
    expect([...PLAYBACK_SPEEDS]).toEqual([1, 1.25, 1.5, 2]);
  });

  it("reads 1x when nothing is stored", () => {
    expect(readPlaybackSpeedPref()).toBe(1);
    expect(readStoredPlaybackSpeed()).toBe(1);
  });

  it("round-trips every preset", () => {
    for (const speed of PLAYBACK_SPEEDS) {
      expect(writePlaybackSpeedPref(speed)).toBe(true);
      expect(localStorage.getItem(PLAYBACK_SPEED_STORAGE_KEY)).toBe(
        String(speed),
      );
      expect(readPlaybackSpeedPref()).toBe(speed);
      expect(readStoredPlaybackSpeed()).toBe(speed);
    }
  });

  it.each(["3", "0", "-1", "1.3", "fast", "", "NaN", "Infinity"])(
    "falls back to 1x for a stored %j",
    (stored) => {
      localStorage.setItem(PLAYBACK_SPEED_STORAGE_KEY, stored);
      expect(readPlaybackSpeedPref()).toBe(1);
      expect(readStoredPlaybackSpeed()).toBe(1);
    },
  );

  it("never throws when storage is blocked and readStoredPlaybackSpeed returns null", () => {
    vi.stubGlobal("localStorage", {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    });
    expect(readPlaybackSpeedPref()).toBe(1);
    expect(readStoredPlaybackSpeed()).toBeNull();
    expect(writePlaybackSpeedPref(1.5)).toBe(false);
  });

  it("tracks failed writes against prior storage and yields when storage changes", () => {
    localStorage.setItem(PLAYBACK_SPEED_STORAGE_KEY, "1.25");
    const setItem = vi
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new DOMException("full", "QuotaExceededError");
      });

    expect(writePlaybackSpeedPref(2)).toBe(false);
    expect(readStoredPlaybackSpeed()).toBeNull();

    setItem.mockRestore();
    localStorage.setItem(PLAYBACK_SPEED_STORAGE_KEY, "1.5");
    expect(readStoredPlaybackSpeed()).toBe(1.5);
  });

  it("clears unpersisted-write suppression when a matching storage event arrives", () => {
    const setItem = vi
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new DOMException("full", "QuotaExceededError");
      });
    expect(writePlaybackSpeedPref(2)).toBe(false);
    expect(readStoredPlaybackSpeed()).toBeNull();
    setItem.mockRestore();

    const received: number[] = [];
    const off = onPlaybackSpeedPrefChange((speed) => received.push(speed));
    window.dispatchEvent(
      new StorageEvent("storage", {
        key: PLAYBACK_SPEED_STORAGE_KEY,
        newValue: null,
        storageArea: window.localStorage,
      }),
    );
    off();
    expect(received).toEqual([1]);
    expect(readStoredPlaybackSpeed()).toBe(1);
  });

  it("steps through the presets and wraps 2x to 1x", () => {
    expect(nextPlaybackSpeed(1)).toBe(1.25);
    expect(nextPlaybackSpeed(1.25)).toBe(1.5);
    expect(nextPlaybackSpeed(1.5)).toBe(2);
    expect(nextPlaybackSpeed(2)).toBe(1);
  });

  it("steps an unknown rate to the first preset after 1x", () => {
    expect(nextPlaybackSpeed(4)).toBe(1);
  });

  it("formats with the multiplication sign", () => {
    expect(formatPlaybackSpeed(1.5)).toBe("1.5×");
    expect(formatPlaybackSpeed(2)).toBe("2×");
  });
});

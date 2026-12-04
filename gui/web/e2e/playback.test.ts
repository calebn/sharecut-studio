import type { Locator } from "@playwright/test";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  expectPausedClockToHold,
  PAUSE_HOLD_MS,
  PLAYBACK_ADVANCE_SEC,
  playButton,
} from "./playback";

describe("playButton", () => {
  it("queries the exact Play button", () => {
    const getByRole = vi.fn(() => "the-play-button");
    const page = { getByRole } as never;
    expect(playButton(page)).toBe("the-play-button");
    expect(getByRole).toHaveBeenCalledWith("button", {
      name: "Play",
      exact: true,
    });
  });
});

describe("playback timing constants", () => {
  it("are positive", () => {
    expect(PLAYBACK_ADVANCE_SEC).toBeGreaterThan(0);
    expect(PAUSE_HOLD_MS).toBeGreaterThan(0);
  });
});

describe("paused Player clock observation", () => {
  let clock: HTMLSpanElement;
  let locator: Locator;

  beforeEach(() => {
    vi.useFakeTimers();
    clock = document.createElement("span");
    clock.textContent = "00:05.250";
    document.body.append(clock);
    locator = {
      evaluate: (
        observe: (element: Element, duration: number) => Promise<void>,
        duration: number,
      ) => observe(clock, duration),
    } as Locator;
  });

  afterEach(() => {
    clock.remove();
    vi.useRealTimers();
  });

  it("observes the entire interval for a stationary clock", async () => {
    const completed = vi.fn();
    const held = expectPausedClockToHold(locator).then(completed);
    await vi.advanceTimersByTimeAsync(PAUSE_HOLD_MS - 1);
    expect(completed).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await held;
    expect(completed).toHaveBeenCalledOnce();
  });

  it.each(["text replacement", "character data"])(
    "rejects a delayed change and revert via %s",
    async (method) => {
      const held = expectPausedClockToHold(locator);
      const rejection = expect(held).rejects.toThrow(
        "Paused Player clock changed from 00:05.250 to 00:05.500",
      );
      await vi.advanceTimersByTimeAsync(PAUSE_HOLD_MS / 2);
      const target = method === "text replacement" ? clock : clock.firstChild!;
      target.textContent = "00:05.500";
      target.textContent = "00:05.250";
      await rejection;
      expect(vi.getTimerCount()).toBe(0);
    },
  );
});

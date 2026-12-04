import { expect, type Locator, type Page } from "@playwright/test";
import { parseTimecodeSec } from "./timecode";

/** Play must move the Player clock past its start by more than this (s). */
export const PLAYBACK_ADVANCE_SEC = 0.25;
/** A paused clock must hold still for this long (ms). */
export const PAUSE_HOLD_MS = 600;

/** The Player's Play button (exact, so it never matches "Play from…"). */
export function playButton(page: Page) {
  return page.getByRole("button", { name: "Play", exact: true });
}

export async function expectPlaybackProgress(
  clock: Locator,
  afterSeconds: number,
  timeout?: number,
): Promise<number> {
  let observed = Number.NaN;
  await expect
    .poll(
      async () => {
        observed = parseTimecodeSec(await clock.innerText());
        return observed;
      },
      { timeout, intervals: [100, 250] },
    )
    .toBeGreaterThan(afterSeconds);
  return observed;
}

/** Watch the real displayed clock for the full pause window. */
export async function expectPausedClockToHold(clock: Locator): Promise<void> {
  await clock.evaluate(
    (element, duration) =>
      new Promise<void>((resolve, reject) => {
        const paused = element.textContent;
        const observer = new MutationObserver((records) => {
          // Old values catch a clock change that was reverted in the same task.
          const previous = records
            .flatMap((record) =>
              record.type === "characterData"
                ? [record.oldValue]
                : Array.from(record.removedNodes, (node) => node.textContent),
            )
            .find((text) => text !== paused);
          const current = element.textContent;
          const changed = current !== paused ? current : previous;
          if (changed === undefined) return;
          observer.disconnect();
          clearTimeout(deadline);
          reject(
            new Error(
              `Paused Player clock changed from ${paused} to ${changed}`,
            ),
          );
        });
        observer.observe(element, {
          childList: true,
          characterDataOldValue: true,
          subtree: true,
        });
        const deadline = setTimeout(() => {
          observer.disconnect();
          if (element.isConnected) resolve();
          else
            reject(
              new Error("Paused Player clock detached during observation"),
            );
        }, duration);
      }),
    PAUSE_HOLD_MS,
  );
}

/**
 * Click Play, see the Player clock pass its start by
 * `PLAYBACK_ADVANCE_SEC`, click Pause, and see the clock hold for
 * `PAUSE_HOLD_MS`. The caller picks the audition path first (host Original,
 * guest proxies).
 */
export async function expectPlaybackAdvancesThenHolds(
  page: Page,
): Promise<void> {
  const play = playButton(page);
  // The host Player is the bar in the frame; a viewer guest's is the expanded form.
  const clock = page.locator(
    ".stage-frame-player .sys-player-now, .sys-player--expanded .sys-player-now",
  );
  const initial = parseTimecodeSec(await clock.innerText());
  await play.click();
  await expect(page.getByRole("button", { name: "Pause" })).toBeVisible();
  await expectPlaybackProgress(clock, initial + PLAYBACK_ADVANCE_SEC);
  await page.getByRole("button", { name: "Pause" }).click();
  await expect(play).toBeVisible();
  await expectPausedClockToHold(clock);
}

export async function seekTo(page: Page, sec: number): Promise<void> {
  await page.evaluate(() => {
    if (document.activeElement instanceof HTMLElement) {
      document.activeElement.blur();
    }
  });
  await page.keyboard.press("Home");
  for (let i = 0; i < sec; i++) {
    await page.keyboard.press("ArrowRight");
  }
}

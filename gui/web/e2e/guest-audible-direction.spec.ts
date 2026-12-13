import { expect, type Locator, type Page, test } from "@playwright/test";
import { installAudioTap, TapRecorder } from "./audioTap";
import { playButton } from "./playback";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import { setAudition } from "./stageNav";
import { parseTimecodeSec } from "./timecode";
import {
  AUDIBLE_RMS,
  isAscending,
  isDescending,
  loudestRms,
  stepRuns,
} from "./toneAnalysis";
import { createToneProject, TONE_PROJECT_SEC } from "./toneProject";
import { toneStepAt, toneStepCount } from "./toneWav";
import {
  installTransportProbe,
  reachedPlaying,
  transportMessages,
} from "./transportProbe";
import { withBrowserPages } from "./twoBrowserPages";

const STEPS = toneStepCount(TONE_PROJECT_SEC);
const SEEK_SLACK_SEC = 0.4;
const LOUD_RMS = AUDIBLE_RMS * 2;

interface Guest {
  page: Page;
  tap: TapRecorder;
  clock: Locator;
  runs(): Promise<number[]>;
  seekTo(fraction: number): Promise<number>;
  play(): Promise<void>;
  setRate(rate: number): Promise<void>;
}

async function seekSlider(
  page: Page,
  strip: Locator,
  clock: Locator,
  fraction: number,
): Promise<number> {
  const now = async () => parseTimecodeSec(await clock.innerText());
  await strip.scrollIntoViewIfNeeded();
  const box = (await strip.boundingBox())!;
  await page.mouse.click(box.x + box.width * fraction, box.y + box.height / 2);
  const target = fraction * TONE_PROJECT_SEC;
  await expect
    .poll(async () => Math.abs((await now()) - target), {
      message: `playhead within ${SEEK_SLACK_SEC}s of ${target}s`,
    })
    .toBeLessThan(SEEK_SLACK_SEC);
  return now();
}

async function withGuest(
  browser: Parameters<typeof withBrowserPages>[0],
  run: (guest: Guest) => Promise<void>,
): Promise<void> {
  await withShareableProject(
    async (projectPath) =>
      withBrowserPages(browser, [{}, {}], async ([host, page]) => {
        await openHostShare(host!, projectPath);
        const token = await createReviewShare(host!, projectPath, "commenter");
        const guestPage = page!;
        await installTransportProbe(guestPage);
        await installAudioTap(guestPage);
        await openGuestShare(guestPage, token);
        await guestPage
          .getByRole("button", { name: "Dismiss hint" })
          .click({ timeout: 1_000 })
          .catch(() => undefined);
        const tap = new TapRecorder(guestPage);
        const clock = guestPage.locator(".sys-player-now");
        const strip = guestPage
          .locator(".sys-player--expanded")
          .getByRole("slider", { name: "Episode overview", exact: true });
        await run({
          page: guestPage,
          tap,
          clock,
          runs: async () => {
            await tap.pull();
            return stepRuns(tap.frames, tap.sampleRate, STEPS);
          },
          seekTo: (fraction) => seekSlider(guestPage, strip, clock, fraction),
          play: async () => {
            await playButton(guestPage).click();
            await expect
              .poll(async () =>
                reachedPlaying((await transportMessages(guestPage)).messages),
              )
              .toBe(true);
          },
          setRate: async (rate) => {
            await expect
              .poll(() =>
                guestPage.evaluate(() =>
                  Boolean(
                    (window as unknown as Record<string, unknown>)
                      .__SHARECUT_E2E_TRANSPORT,
                  ),
                ),
              )
              .toBe(true);
            await guestPage.evaluate((value) => {
              (
                window as unknown as {
                  __SHARECUT_E2E_TRANSPORT: {
                    setPlaybackRate(rate: number): void;
                  };
                }
              ).__SHARECUT_E2E_TRANSPORT.setPlaybackRate(value);
            }, rate);
            await expect
              .poll(async () =>
                (await transportMessages(guestPage)).messages.some(
                  (m) => m.kind === "rate" && m.rate === rate,
                ),
              )
              .toBe(true);
          },
        });
      }),
    switchE2eProject,
    createToneProject,
  );
}

async function expectRuns(guest: Guest, count: number, what: string) {
  await expect
    .poll(async () => (await guest.runs()).length, {
      timeout: 20_000,
      message: `${what}: at least ${count} distinct tone steps heard at the destination`,
    })
    .toBeGreaterThanOrEqual(count);
}

test("a guest plays forward audibly from the playhead, tone steps ascending", async ({
  browser,
}) => {
  await withGuest(browser, async (guest) => {
    const from = await guest.seekTo(0.35);
    await guest.tap.restart();
    await guest.play();
    await expectRuns(guest, 2, "forward play");
    const runs = await guest.runs();
    const detail = `from ${from}s, steps ${JSON.stringify(runs)}`;
    expect(runs[0], detail).toBe(toneStepAt(from));
    expect(isAscending(runs), detail).toBe(true);
    expect(loudestRms(guest.tap.frames), detail).toBeGreaterThan(LOUD_RMS);
  });
});

test("a guest presses J to play in reverse (-1x, -2x, -4x) audibly, tone steps descending", async ({
  browser,
}) => {
  await withGuest(browser, async (guest) => {
    const from = await guest.seekTo(0.8);
    await guest.tap.restart();
    await guest.page.keyboard.press("j");
    await expect(
      guest.page.getByRole("button", { name: "Playback speed, -1×" }),
    ).toBeVisible();
    await expect
      .poll(async () =>
        reachedPlaying((await transportMessages(guest.page)).messages),
      )
      .toBe(true);
    await expectRuns(guest, 2, "guest J reverse play");
    const runs = await guest.runs();
    const detail = `from ${from}s, steps ${JSON.stringify(runs)}`;
    expect(runs[0], detail).toBe(toneStepAt(from));
    expect(isDescending(runs), detail).toBe(true);
    expect(loudestRms(guest.tap.frames), detail).toBeGreaterThan(LOUD_RMS);

    await guest.page.keyboard.press("j");
    await expect(
      guest.page.getByRole("button", { name: "Playback speed, -2×" }),
    ).toBeVisible();
    await guest.page.keyboard.press("j");
    await expect(
      guest.page.getByRole("button", { name: "Playback speed, -4×" }),
    ).toBeVisible();
    await guest.page.keyboard.press("k");
    await expect(
      guest.page.getByRole("button", { name: "Playback speed, 1×" }),
    ).toBeVisible();
  });
});

test("host presses J to play in reverse audibly across Full mix and Original, and stops at zero", async ({
  browser,
}) => {
  await withShareableProject(
    async (projectPath) =>
      withBrowserPages(browser, [{}], async ([host]) => {
        const page = host!;
        await installTransportProbe(page);
        await installAudioTap(page);
        await openHostShare(page, projectPath);
        const tap = new TapRecorder(page);
        const clock = page.locator(".stage-frame-player .sys-player-now");
        const goTo = async (sec: number) => {
          await page.locator(".stage-frame-player .sys-player-time").click();
          const field = page.getByRole("textbox", { name: "Go to time" });
          await field.fill(String(sec));
          await page.keyboard.press("Enter");
          await expect
            .poll(
              async () =>
                Math.abs(parseTimecodeSec(await clock.innerText()) - sec),
              { message: `host playhead within ${SEEK_SLACK_SEC}s of ${sec}s` },
            )
            .toBeLessThan(SEEK_SLACK_SEC);
          return parseTimecodeSec(await clock.innerText());
        };

        const runs = async () => {
          await tap.pull();
          return stepRuns(tap.frames, tap.sampleRate, STEPS);
        };

        const mixFrom = await goTo(7.5);
        await tap.restart();
        await page.keyboard.press("j");
        await expect(
          page.getByRole("button", { name: "Playback speed, -1×" }),
        ).toBeVisible();
        await expect
          .poll(async () =>
            reachedPlaying((await transportMessages(page)).messages),
          )
          .toBe(true);
        await expect
          .poll(async () => (await runs()).length, {
            timeout: 20_000,
            message: "host mix J reverse: at least 2 distinct tone steps",
          })
          .toBeGreaterThanOrEqual(2);
        const mixRuns = await runs();
        const mixDetail = `host mix from ${mixFrom}s, steps ${JSON.stringify(mixRuns)}`;
        expect(mixRuns[0], mixDetail).toBe(toneStepAt(mixFrom));
        expect(isDescending(mixRuns), mixDetail).toBe(true);
        expect(loudestRms(tap.frames), mixDetail).toBeGreaterThan(LOUD_RMS);

        await page.keyboard.press("j");
        await expect(
          page.getByRole("button", { name: "Playback speed, -2×" }),
        ).toBeVisible();
        await page.keyboard.press("k");
        await expect(
          page.getByRole("button", { name: "Playback speed, 1×" }),
        ).toBeVisible();

        await setAudition(page, "raw");
        const rawFrom = await goTo(2.5);
        await tap.restart();
        await page.keyboard.press("j");
        await expect(
          page.getByRole("button", { name: "Playback speed, -1×" }),
        ).toBeVisible();
        await expect
          .poll(
            async () =>
              (await transportMessages(page)).messages.some(
                (m) => m.kind === "edge" && m.side === "start",
              ),
            {
              timeout: 20_000,
              message: "host raw reverse stops at start edge",
            },
          )
          .toBe(true);
        const rawRuns = await runs();
        const rawDetail = `host raw from ${rawFrom}s, steps ${JSON.stringify(rawRuns)}`;
        expect(rawRuns[0], rawDetail).toBe(toneStepAt(rawFrom));
        expect(isDescending(rawRuns), rawDetail).toBe(true);
        expect(loudestRms(tap.frames), rawDetail).toBeGreaterThan(LOUD_RMS);
        await expect
          .poll(async () => parseTimecodeSec(await clock.innerText()), {
            message: "host clock rests at 0 after the start edge",
          })
          .toBeLessThan(SEEK_SLACK_SEC);
      }),
    switchE2eProject,
    createToneProject,
  );
});

test("a guest playing in reverse stops at zero with a start edge and a paused engine", async ({
  browser,
}) => {
  await withGuest(browser, async (guest) => {
    await guest.seekTo(0.25);
    await guest.setRate(-1);
    await guest.tap.restart();
    await guest.play();
    await expectRuns(guest, 1, "reverse play before the edge");
    await expect
      .poll(
        async () =>
          (await transportMessages(guest.page)).messages.some(
            (m) => m.kind === "edge" && m.side === "start",
          ),
        { timeout: 20_000, message: "the worklet reports a start edge" },
      )
      .toBe(true);
    await expect(playButton(guest.page)).toBeVisible();
    await expect
      .poll(
        async () => {
          const { messages } = await transportMessages(guest.page);
          return messages.findLast((m) => m.kind === "tick");
        },
        {
          message:
            "the last transport tick after the edge is parked or stopped",
        },
      )
      .toMatchObject({ state: expect.stringMatching(/^(parked|stopped)$/) });
    await expect
      .poll(async () => parseTimecodeSec(await guest.clock.innerText()), {
        message: "clock rests at 0 after the start edge",
      })
      .toBeLessThan(SEEK_SLACK_SEC);
    await expect
      .poll(
        async () => {
          await guest.tap.pull();
          const tail = guest.tap.frames.slice(-8);
          return tail.length === 8 ? loudestRms(tail) : 1;
        },
        { message: "the last 8 tap frames after the edge are silent" },
      )
      .toBeLessThan(AUDIBLE_RMS);
  });
});

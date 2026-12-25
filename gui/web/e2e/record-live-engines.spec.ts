import os from "node:os";
import {
  type BrowserContextOptions,
  devices,
  expect,
  firefox,
  type Page,
  test,
} from "@playwright/test";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  expectHears,
  GUEST_HZ,
  HOST_HZ,
  meterSpeakers,
  PLAIN_LOCAL_IPS,
  toneMicrophone,
} from "./liveTones";
import {
  createRecordRoom,
  joinAsGuest,
  openHostRecordRoom,
  openRecordLink,
} from "./recordRoom";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS, PLAIN_LOCAL_IPS] },
});

const LAPTOP = { viewport: { width: 1280, height: 800 } };

/**
 * Firefox contexts, whatever engine the project runs. `args` is given so the
 * project's Chromium switches don't reach it. Firefox won't start as root with
 * somebody else's home, which is what a container job gives it.
 */
const FIREFOX = {
  newContext: (options?: BrowserContextOptions) =>
    firefox.launchPersistentContext("", {
      ...options,
      args: [],
      env: { ...process.env, HOME: os.userInfo().homedir },
      firefoxUserPrefs: {
        "media.autoplay.default": 0,
        "media.autoplay.blocking_policy": 0,
        "media.cubeb.force_sample_rate": 48_000,
        "media.peerconnection.ice.obfuscate_host_addresses": false,
      },
    }),
};

/**
 * GitHub's container has no sound card. Firefox still runs the audio graph then,
 * on a clock of its own, but `resume()` waits for a card for good and `state`
 * stays "suspended". This reports the graph as it is: running.
 */
async function runWithoutSoundCard(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const resume = AudioContext.prototype.resume;
    AudioContext.prototype.resume = function (this: AudioContext) {
      void resume.call(this).catch(() => undefined);
      return Promise.resolve();
    };
    const state = Object.getOwnPropertyDescriptor(
      BaseAudioContext.prototype,
      "state",
    );
    Object.defineProperty(AudioContext.prototype, "state", {
      configurable: true,
      get(this: AudioContext) {
        const real = state?.get?.call(this) as AudioContextState;
        return real === "suspended" ? "running" : real;
      },
    });
  });
}

/** How far the graph's clock gets in a second, and how loud a test tone is in it. */
function graphRuns(page: Page): Promise<{ clock: number; level: number }> {
  return page.evaluate(async () => {
    const ctx = new AudioContext();
    void ctx.resume();
    const tone = new OscillatorNode(ctx, { frequency: 700 });
    const meter = new AnalyserNode(ctx);
    tone.connect(meter).connect(ctx.destination);
    tone.start();
    await new Promise((resolve) => setTimeout(resolve, 1_000));
    const samples = new Float32Array(meter.fftSize);
    meter.getFloatTimeDomainData(samples);
    return { clock: ctx.currentTime, level: Math.max(...samples) };
  });
}

test("a Chromium host and a Firefox guest hear each other", async ({
  browser,
  baseURL,
}) => {
  test.setTimeout(90_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP], async ([hostPage]) => {
      await withBrowserPages(
        FIREFOX,
        [{ ...devices["Desktop Firefox"], ...LAPTOP, baseURL }],
        async ([guestPage]) => {
          const host = hostPage!;
          const guest = guestPage!;
          await runWithoutSoundCard(guest);
          for (const page of [host, guest]) await meterSpeakers(page);
          await toneMicrophone(host, HOST_HZ);
          await toneMicrophone(guest, GUEST_HZ);
          await openProject(host, projectPath);
          await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
          const room = await createRecordRoom(host, projectPath);
          await openHostRecordRoom(host);
          await openRecordLink(guest, room.guest.token);
          const graph = await graphRuns(guest);
          console.log("firefox graph", JSON.stringify(graph));
          expect.soft(graph.level, "Firefox plays sound").toBeGreaterThan(0.5);
          await joinAsGuest(guest, room.guest.token, "Sam");

          await expectHears(guest, HOST_HZ, "Firefox hears Chromium");
          await expectHears(host, GUEST_HZ, "Chromium hears Firefox");
        },
      );
    });
  }, switchE2eProject);
});

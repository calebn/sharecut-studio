import { expect, type Page, test } from "@playwright/test";
import { installAudioTap, TapRecorder } from "./audioTap";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  createRecordRoom,
  joinAsGuest,
  joinAsProducer,
  openHostRecordRoom,
  roomPill,
} from "./recordRoom";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

test.use({ launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] } });

const HOST_HZ = 500;
const GUEST_HZ = 1300;
const HEARD = 0.05;
const LAPTOP = { viewport: { width: 1280, height: 800 } };

type SinkWindow = Window & { liveSinks?: HTMLMediaElement[] };

async function toneMicrophone(page: Page, hz: number): Promise<void> {
  await page.addInitScript((frequency) => {
    const ctxs: AudioContext[] = [];
    navigator.mediaDevices.getUserMedia = async () => {
      const ctx = ctxs[0] ?? new AudioContext();
      ctxs[0] = ctx;
      await ctx.resume();
      const osc = ctx.createOscillator();
      osc.frequency.value = frequency;
      const out = ctx.createMediaStreamDestination();
      osc.connect(out);
      osc.start();
      return out.stream;
    };
  }, hz);
}

async function watchSinks(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const w = window as SinkWindow;
    w.liveSinks = [];
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function (this: HTMLMediaElement) {
      if (this.srcObject) w.liveSinks?.push(this);
      return play.call(this);
    };
  });
}

function amplitude(samples: number[], hz: number, rate: number): number {
  let re = 0;
  let im = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const window = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / samples.length);
    const phase = (2 * Math.PI * hz * i) / rate;
    re += samples[i]! * window * Math.cos(phase);
    im += samples[i]! * window * Math.sin(phase);
  }
  return (4 * Math.hypot(re, im)) / samples.length;
}

async function heard(page: Page, hz: number): Promise<number> {
  const tap = await new TapRecorder(page).pull();
  return Math.max(
    0,
    ...tap.frames.slice(-10).map((f) => amplitude(f, hz, tap.sampleRate)),
  );
}

async function expectHears(page: Page, hz: number, who: string) {
  await expect
    .poll(() => heard(page, hz), { message: who, timeout: 30_000 })
    .toBeGreaterThan(HEARD);
}

async function expectSilent(page: Page, hz: number, who: string) {
  await expect
    .poll(() => heard(page, hz), { message: who, timeout: 15_000 })
    .toBeLessThan(HEARD / 5);
}

test("people in a record room hear each other, and a producer hears them", async ({
  browser,
}) => {
  test.setTimeout(180_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [LAPTOP, LAPTOP, LAPTOP],
      async ([hostPage, guestPage, producerPage]) => {
        const host = hostPage!;
        const guest = guestPage!;
        const producer = producerPage!;
        for (const page of [host, guest, producer]) {
          await installAudioTap(page);
          await watchSinks(page);
        }
        await toneMicrophone(host, HOST_HZ);
        await toneMicrophone(guest, GUEST_HZ);
        await openProject(host, projectPath);
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        await openHostRecordRoom(host);
        await joinAsGuest(guest, room.guest.token, "Sam");

        await expectHears(guest, HOST_HZ, "guest hears the host");
        await expectHears(host, GUEST_HZ, "host hears the guest");

        await joinAsProducer(producer, room.producer.token, "Pat");
        await expectHears(producer, HOST_HZ, "producer hears the host");
        await expectHears(producer, GUEST_HZ, "producer hears the guest");

        const muted = await guest.evaluate(() =>
          ((window as SinkWindow).liveSinks ?? []).map((el) => el.muted),
        );
        expect(muted.length).toBeGreaterThan(0);
        expect(muted.every(Boolean)).toBe(true);

        await guest.getByRole("button", { name: /^Mute/ }).click();
        await expectSilent(host, GUEST_HZ, "host stops hearing a muted guest");
        await guest.getByRole("button", { name: /^Unmute/ }).click();
        await expectHears(host, GUEST_HZ, "host hears the guest again");

        await guest.reload();
        await expect(roomPill(guest)).toBeVisible();
        await expectHears(guest, HOST_HZ, "reloaded guest hears the host");
        await expectHears(host, GUEST_HZ, "host hears the reloaded guest");
      },
    );
  }, switchE2eProject);
});

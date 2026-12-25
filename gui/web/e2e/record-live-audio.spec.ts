import { expect, type Page, test } from "@playwright/test";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  createRecordRoom,
  joinAsGuest,
  joinAsProducer,
  openHostRecordRoom,
} from "./recordRoom";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

test.use({
  launchOptions: {
    args: [
      ...CHROMIUM_FAKE_MEDIA_ARGS,
      "--disable-features=WebRtcHideLocalIpsWithMdns",
    ],
  },
});

const HOST_HZ = 500;
const GUEST_HZ = 1300;
const HEARD = 0.05;
const HELD_READINGS = 5;
const LAPTOP = { viewport: { width: 1280, height: 800 } };

type SinkWindow = Window & { liveSinks?: HTMLMediaElement[] };
type MeterWindow = Window & { speakerMeters?: AnalyserNode[] };

async function meterSpeakers(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const w = window as MeterWindow;
    w.speakerMeters = [];
    const meters = new Map<BaseAudioContext, AnalyserNode>();
    const connect = AudioNode.prototype.connect as (...a: unknown[]) => unknown;
    AudioNode.prototype.connect = function (
      this: AudioNode,
      ...args: unknown[]
    ) {
      const target = args[0];
      if (target instanceof AudioDestinationNode) {
        let meter = meters.get(target.context);
        if (!meter) {
          meter = new AnalyserNode(target.context, { fftSize: 4096 });
          meters.set(target.context, meter);
          w.speakerMeters?.push(meter);
        }
        connect.call(this, meter);
      }
      return connect.apply(this, args);
    } as typeof AudioNode.prototype.connect;
  });
}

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

async function heard(page: Page, hz: number): Promise<number> {
  return page.evaluate((frequency) => {
    let loudest = 0;
    for (const meter of (window as MeterWindow).speakerMeters ?? []) {
      if (meter.context.state !== "running") continue;
      const samples = new Float32Array(meter.fftSize);
      meter.getFloatTimeDomainData(samples);
      const step = (2 * Math.PI * frequency) / meter.context.sampleRate;
      let re = 0;
      let im = 0;
      for (const [i, sample] of samples.entries()) {
        const hann = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / samples.length);
        re += sample * hann * Math.cos(step * i);
        im += sample * hann * Math.sin(step * i);
      }
      loudest = Math.max(loudest, (4 * Math.hypot(re, im)) / samples.length);
    }
    return loudest;
  }, hz);
}

/**
 * A tone holds from one reading to the next. Undecrypted audio decodes to loud
 * noise, which passes the level at any one frequency only now and then (#6752).
 */
async function expectHears(page: Page, hz: number, who: string) {
  let held = 0;
  await expect
    .poll(
      async () => {
        held = (await heard(page, hz)) > HEARD ? held + 1 : 0;
        return held;
      },
      { message: who, intervals: [200], timeout: 30_000 },
    )
    .toBeGreaterThanOrEqual(HELD_READINGS);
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
          await meterSpeakers(page);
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

        await guest.goto("about:blank");
        await joinAsGuest(guest, room.guest.token, "Sam");
        await expectHears(guest, HOST_HZ, "rejoined guest hears the host");
        await expectHears(host, GUEST_HZ, "host hears the rejoined guest");

        await producer.goto("about:blank");
        await joinAsProducer(producer, room.producer.token, "Pat");
        await expectHears(
          producer,
          HOST_HZ,
          "rejoined producer hears the host",
        );
        await expectHears(
          producer,
          GUEST_HZ,
          "rejoined producer hears the guest",
        );
      },
    );
  }, switchE2eProject);
});

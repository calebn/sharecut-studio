import { expect, type Page } from "@playwright/test";

/** What a host's and a guest's stub microphone plays. */
export const HOST_HZ = 500;
export const GUEST_HZ = 1300;
const HEARD = 0.05;
const HELD_READINGS = 5;

/** Host candidates by address: a page in a container can't look up mDNS names. */
export const PLAIN_LOCAL_IPS = "--disable-features=WebRtcHideLocalIpsWithMdns";

export type SinkWindow = Window & { liveSinks?: HTMLMediaElement[] };
type MeterWindow = Window & { speakerMeters?: AnalyserNode[] };

export async function meterSpeakers(page: Page): Promise<void> {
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

export async function toneMicrophone(page: Page, hz: number): Promise<void> {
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

export async function watchSinks(page: Page): Promise<void> {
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

export async function heard(page: Page, hz: number): Promise<number> {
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
export async function expectHears(page: Page, hz: number, who: string) {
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

export async function expectSilent(page: Page, hz: number, who: string) {
  await expect
    .poll(() => heard(page, hz), { message: who, timeout: 15_000 })
    .toBeLessThan(HEARD / 5);
}

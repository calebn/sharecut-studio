import { execFile } from "node:child_process";
import { promisify } from "node:util";
import type { Page } from "@playwright/test";

type FlashAndBeepWindow = Window & { __deviceClockSec?: () => number };

/** From one beep to the next. They repeat only after 6.67 s, so a whole one off can't hide. */
const GAPS_SEC = [1, 1.31, 0.87, 1.53, 1.17, 0.79];

/**
 * Replace the camera and the microphone with two that show and sound the same
 * moments: the picture goes white when a beep starts.
 */
export async function stubFlashAndBeep(page: Page): Promise<void> {
  await page.addInitScript((gaps) => {
    const FLASH_SEC = 0.12;
    const CAMERA_FPS = 30;
    let ctx: AudioContext | null = null;
    let sound: MediaStreamAudioDestinationNode | null = null;
    const beeps: number[] = [];

    const devices = async () => {
      if (!ctx || !sound) {
        const opened = new AudioContext({ sampleRate: 48_000 });
        const out = opened.createMediaStreamDestination();
        ctx = opened;
        sound = out;
        // A quiet room, as every microphone hears one.
        const room = opened.createBufferSource();
        room.buffer = opened.createBuffer(1, 48_000 * 11, 48_000);
        const noise = room.buffer.getChannelData(0);
        for (let i = 0; i < noise.length; i += 1) {
          noise[i] = (Math.random() - 0.5) * 0.004;
        }
        room.loop = true;
        room.connect(out);
        room.start();
        let next = 1;
        const schedule = () => {
          while (next < opened.currentTime + 5) {
            const tone = opened.createOscillator();
            const level = opened.createGain();
            tone.frequency.setValueAtTime(500 + 150 * (beeps.length % 7), next);
            tone.frequency.linearRampToValueAtTime(3000, next + FLASH_SEC);
            level.gain.value = 0.5;
            tone.connect(level).connect(out);
            tone.start(next);
            tone.stop(next + FLASH_SEC);
            beeps.push(next);
            next += gaps[(beeps.length - 1) % gaps.length] ?? 1;
          }
        };
        schedule();
        setInterval(schedule, 500);
        (window as FlashAndBeepWindow).__deviceClockSec = () =>
          opened.currentTime;
      }
      if (ctx.state === "suspended") await ctx.resume();
      return { ctx, sound };
    };

    const camera = (clock: AudioContext): MediaStreamTrack => {
      const canvas = document.createElement("canvas");
      canvas.width = 320;
      canvas.height = 180;
      const paint = canvas.getContext("2d");
      let frame = 0;
      setInterval(() => {
        if (!paint) return;
        const now = clock.currentTime;
        const lit = beeps.some((at) => now >= at && now < at + FLASH_SEC);
        paint.fillStyle = lit ? "#fff" : "#000";
        paint.fillRect(0, 0, 320, 180);
        // A picture that stands still gives no frames.
        frame += 1;
        paint.fillStyle = "#777";
        paint.fillRect(frame % 320, 0, 4, 4);
      }, 8);
      const [track] = canvas.captureStream(CAMERA_FPS).getVideoTracks();
      if (!track) throw new Error("the canvas has no video track");
      return track;
    };

    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: async (wanted: MediaStreamConstraints) => {
          const { ctx, sound } = await devices();
          const tracks: MediaStreamTrack[] = [];
          if (wanted.audio) {
            tracks.push(...sound.stream.getAudioTracks().map((t) => t.clone()));
          }
          if (wanted.video) tracks.push(camera(ctx));
          return new MediaStream(tracks);
        },
        enumerateDevices: async (): Promise<MediaDeviceInfo[]> => [],
      },
    });
  }, GAPS_SEC);
}

/** The clock that both devices of the page go by. */
export const deviceClockSec = (page: Page): Promise<number> =>
  page.evaluate(() => (window as FlashAndBeepWindow).__deviceClockSec?.() ?? 0);

/**
 * The seconds at which *values* gets loud or bright again after *quietSec* of
 * neither. One right at the start may have begun before it, so it doesn't count.
 */
export function onsets(
  values: ArrayLike<number>,
  rate: number,
  quietSec: number,
): number[] {
  let most = 0;
  for (let i = 0; i < values.length; i += 1) {
    most = Math.max(most, Math.abs(values[i] ?? 0));
  }
  const quiet = quietSec * rate;
  const found: number[] = [];
  let last = -1;
  for (let i = 0; i < values.length; i += 1) {
    if (Math.abs(values[i] ?? 0) <= most / 2) continue;
    if (i - last > quiet) found.push(i / rate);
    last = i;
  }
  return found;
}

async function decoded(file: string, args: string[]): Promise<Buffer> {
  const { stdout } = await promisify(execFile)(
    process.env.PODCAST_MCP_FFMPEG ?? "ffmpeg",
    ["-v", "error", "-i", file, ...args, "-"],
    { encoding: "buffer", maxBuffer: 256 * 1024 * 1024 },
  );
  return stdout;
}

/** When the beeps of a recording start. */
export async function beepsIn(file: string): Promise<number[]> {
  const rate = 16_000;
  const raw = await decoded(file, [
    ..."-map 0:a:0 -ac 1 -f s16le -ar".split(" "),
    String(rate),
  ]);
  const samples = Array.from({ length: Math.floor(raw.length / 2) }, (_, i) =>
    raw.readInt16LE(i * 2),
  );
  return onsets(samples, rate, 0.4);
}

/** When the flashes of a camera file start, in seconds from the start of the file. */
export async function flashesIn(file: string): Promise<number[]> {
  const rate = 200;
  const even = `fps=${String(rate)}:start_time=0`;
  return onsets(
    await decoded(file, [
      ..."-map 0:v:0 -f rawvideo -vf".split(" "),
      `${even},scale=1:1:flags=area,format=gray`,
    ]),
    rate,
    0.4,
  );
}

export type ShownStretch = {
  /** Where it starts and ends in the show. */
  readonly start: number;
  readonly end: number;
  /** The second of its file at the start, and file seconds for each second of the show. */
  readonly fileSec: number;
  readonly rate: number;
};

/** Where in the show the moments *atSec* of a file are, but those near an end of *shown*. */
export function inShow(
  atSec: readonly number[],
  shown: ShownStretch,
  marginSec = 0,
): number[] {
  if (shown.rate <= 0) return [];
  return atSec
    .map((sec) => shown.start + (sec - shown.fileSec) / shown.rate)
    .filter(
      (sec) => sec >= shown.start + marginSec && sec < shown.end - marginSec,
    );
}

/** How many milliseconds after the closest of *beeps* each of *flashes* comes. */
export function flashLagsMs(
  flashes: readonly number[],
  beeps: readonly number[],
): number[] {
  return flashes.map((flash) => {
    const lags = beeps.map((beep) => flash - beep);
    const closest = lags.reduce(
      (best, lag) => (Math.abs(lag) < Math.abs(best) ? lag : best),
      Number.POSITIVE_INFINITY,
    );
    return Math.round(closest * 1000);
  });
}

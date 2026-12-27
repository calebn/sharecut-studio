import type { Page } from "@playwright/test";

/** What a page's recorders and audio contexts did, in milliseconds of the page's clock. */
export type RecorderLog = {
  readonly recorders: {
    readonly sound: boolean;
    startMs?: number;
    stopMs?: number;
    readonly blobs: { readonly atMs: number; readonly bytes: number }[];
  }[];
  readonly contexts: { readonly atMs: number; readonly state: string }[][];
};

type LoggedWindow = Window & { __recorderLog?: RecorderLog };

/** Keep account of what the page records, for the message of a test that fails. */
export async function logRecorders(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const log: RecorderLog = { recorders: [], contexts: [] };
    (window as LoggedWindow).__recorderLog = log;
    const Recorder = window.MediaRecorder;
    window.MediaRecorder = class extends Recorder {
      readonly entry: RecorderLog["recorders"][number];

      constructor(stream: MediaStream, options?: MediaRecorderOptions) {
        super(stream, options);
        const entry: RecorderLog["recorders"][number] = {
          sound: stream.getAudioTracks().length > 0,
          blobs: [],
        };
        this.entry = entry;
        log.recorders.push(entry);
        this.addEventListener("dataavailable", ({ data }) => {
          entry.blobs.push({ atMs: performance.now(), bytes: data.size });
        });
        this.addEventListener("stop", () => {
          entry.stopMs = performance.now();
        });
      }

      // The start event comes with the first data only.
      override start(timeslice?: number) {
        this.entry.startMs = performance.now();
        super.start(timeslice);
      }
    };
    const Context = window.AudioContext;
    window.AudioContext = class extends Context {
      constructor(options?: AudioContextOptions) {
        super(options);
        const states: RecorderLog["contexts"][number] = [];
        log.contexts.push(states);
        const note = () =>
          states.push({ atMs: performance.now(), state: this.state });
        note();
        this.addEventListener("statechange", note);
      }
    };
  });
}

const seconds = (ms: number | undefined): string =>
  ms === undefined ? "?" : (ms / 1000).toFixed(1);

/**
 * One line for each recorder, with the blobs it gave. The page starts one without sound only when it
 * gave up the sound of the one before, or had none to begin with; then how long nothing had come and
 * the states of the audio contexts tell why.
 */
export function recorderStory({ recorders, contexts }: RecorderLog): string[] {
  const lines = recorders.map((recorder, n) => {
    const blobs = recorder.blobs.map(
      ({ atMs, bytes }) => `${seconds(atMs)} s (${bytes} B)`,
    );
    const line =
      `recorder ${n + 1} ${recorder.sound ? "with" : "without"} sound, ` +
      `${seconds(recorder.startMs)} to ${seconds(recorder.stopMs)} s, gave ${blobs.join(", ") || "nothing"}`;
    const before = recorders[n - 1];
    if (recorder.sound || !before?.sound) return line;
    // The last blob comes with the stop itself.
    const lastMs = before.blobs.at(-2)?.atMs ?? before.startMs ?? 0;
    const quiet = seconds((before.stopMs ?? lastMs) - lastMs);
    return `${line}; the page gave up the sound of the one before, which had been quiet for ${quiet} s`;
  });
  const states = contexts.map(
    (changes, n) =>
      `audio context ${n + 1}: ${changes.map(({ atMs, state }) => `${state} at ${seconds(atMs)} s`).join(", ")}`,
  );
  return [...lines, ...states];
}

export const recorderStoryOf = async (page: Page): Promise<string[]> => {
  const log = await page.evaluate(
    () => (window as LoggedWindow).__recorderLog ?? null,
  );
  return log ? recorderStory(log) : ["the page kept no account"];
};

export type TrackReader = {
  readonly ended: boolean;
  stop(): void;
  resume(): Promise<AudioContextState>;
  drain(untilEpochMs: number): Promise<void>;
};

type Processor = new (options: {
  track: MediaStreamTrack;
  maxBufferSize: number;
}) => { readable: ReadableStream<AudioData> };

type Chunk = { pcm: Float32Array; rate: number; at: number; end: number };

const PROBE_MS = 1000;
const DRAIN_MS = 500;
const CLOCK_JITTER_MS = 1;

function unpack(
  frame: AudioData,
  origin: number,
  earliest: number,
  now: number,
): Chunk | null {
  const {
    timestamp,
    sampleRate: rate,
    numberOfFrames: count,
    numberOfChannels,
  } = frame;
  const at = origin + timestamp / 1000;
  if (
    (numberOfChannels !== 1 && numberOfChannels !== 2) ||
    !Number.isSafeInteger(timestamp) ||
    !Number.isInteger(rate) ||
    rate <= 0 ||
    rate > 384_000 ||
    !Number.isInteger(count) ||
    count <= 0 ||
    count > rate ||
    !Number.isFinite(at) ||
    timestamp / 1000 < earliest ||
    timestamp / 1000 > now + CLOCK_JITTER_MS
  ) {
    return null;
  }
  const pcm = new Float32Array(count);
  frame.copyTo(pcm, { format: "f32-planar", planeIndex: 0 });
  return pcm.every(Number.isFinite)
    ? { pcm, rate, at, end: at + (count * 1000) / rate }
    : null;
}

function connect(stream: MediaStream) {
  const ProcessorCtor = (
    globalThis as typeof globalThis & { MediaStreamTrackProcessor?: Processor }
  ).MediaStreamTrackProcessor;
  const track = stream.getAudioTracks?.()[0];
  if (!ProcessorCtor || track?.readyState !== "live") return null;
  try {
    // Chromium's generated Web Audio track exposed a deviceId without a groupId.
    if (!track.getSettings?.().groupId) return null;
    return new ProcessorCtor({
      track,
      // A 128-packet queue dropped two markers during a 1.8 s main-thread
      // stall. Request about 5 s at the observed 10 ms mic packet cadence.
      maxBufferSize: 512,
    }).readable.getReader();
  } catch {
    // Some browsers expose the constructor only for video.
    return null;
  }
}

/** Reads page-relative audio timestamps without taking ownership of the microphone. */
export async function openTrackReader(
  stream: MediaStream,
  onChunk: (pcm: Float32Array, rate: number, at: number) => void,
  onGap: (from?: number, until?: number) => void,
  signal: AbortSignal,
  onProbe?: (drain: TrackReader["drain"]) => void,
): Promise<TrackReader | null> {
  signal.throwIfAborted();
  const requestedAt = performance.now();
  const earliest = Math.max(0, requestedAt - 100);
  const origin = performance.timeOrigin;
  const connection = connect(stream);
  if (!connection) return null;
  const reader = connection;
  let stopped = false;
  let through = -Infinity;
  let cancelHold: (() => void) | undefined;
  function gap(until?: number) {
    onGap(Number.isFinite(through) ? through : undefined, until);
  }
  const pending = new Set<() => void>();
  const checkDrains = () => {
    for (const check of pending) check();
  };
  function stop() {
    if (stopped) return;
    stopped = true;
    cancelHold?.();
    signal.removeEventListener("abort", stop);
    void reader
      .cancel()
      .catch(() => {})
      .finally(() => reader.releaseLock());
    checkDrains();
  }
  signal.addEventListener("abort", stop, { once: true });
  function drain(until: number) {
    if (stopped || through >= until) return Promise.resolve();
    return new Promise<void>((resolve) => {
      const check = () => {
        if (stopped || through >= until) finish();
      };
      function finish() {
        clearTimeout(timer);
        pending.delete(check);
        resolve();
      }
      const timer = setTimeout(() => {
        finish();
        gap();
      }, DRAIN_MS);
      pending.add(check);
    });
  }
  async function next(): Promise<Chunk | null | undefined> {
    const { done, value } = await reader.read();
    if (done) return;
    try {
      if (stopped) return;
      return unpack(value, origin, earliest, performance.now());
    } catch {
      return null;
    } finally {
      value.close();
    }
  }
  // A gate can close before the first frame arrives. Register its drain now.
  onProbe?.(drain);
  const timeout = setTimeout(stop, PROBE_MS);
  const first = await next().catch(() => null);
  clearTimeout(timeout);
  if (!first || stopped) {
    stop();
    signal.throwIfAborted();
    onGap();
    return null;
  }
  function waitForPacketEnd(ms: number) {
    return new Promise<void>((resolve) => {
      const timer = setTimeout(finish, Math.ceil(ms));
      function finish() {
        clearTimeout(timer);
        cancelHold = undefined;
        resolve();
      }
      cancelHold = finish;
    });
  }
  async function pump(initial: Chunk) {
    let chunk: Chunk | null = initial;
    let lastRate = initial.rate;
    let missing = false;
    try {
      while (!stopped) {
        if (chunk) {
          const remaining = chunk.end - (origin + performance.now());
          if (remaining > 0) {
            await waitForPacketEnd(remaining);
            if (stopped) return;
          }
        }
        if (
          chunk === null ||
          chunk.end > origin + performance.now() ||
          chunk.at < through - CLOCK_JITTER_MS
        ) {
          if (!missing) gap();
          missing = true;
        } else {
          const { pcm, rate, at } = chunk;
          if (
            through === -Infinity &&
            at > origin + requestedAt + CLOCK_JITTER_MS
          ) {
            onGap(origin + requestedAt, at);
          } else if (
            through !== -Infinity &&
            (missing || at > through + CLOCK_JITTER_MS || rate !== lastRate)
          ) {
            gap(at);
          }
          missing = false;
          lastRate = rate;
          onChunk(pcm, rate, at);
          through = chunk.end;
          checkDrains();
        }
        if (stopped) return;
        const following = await next();
        if (following === undefined) return;
        chunk = following;
      }
    } finally {
      if (!stopped) {
        stop();
        gap();
      }
    }
  }
  void pump(first).catch(() => {});
  return {
    stop,
    drain,
    get ended() {
      return stopped;
    },
    resume: async () => (stopped ? "closed" : "running"),
  };
}

import { logMicEvent } from "../micDiagnostics";
import keeperProcessorSource from "./keeperProcessor.js?raw";
import keeperProcessorUrl from "./keeperProcessor.js?url";
import { KEEPER_SAMPLE_RATE } from "./pcm";

export const KEEPER_PROCESSOR_NAME = "sharecut-keeper";

export const KEEPER_PROCESSOR_SOURCE = keeperProcessorSource;

export type KeeperTap = {
  readonly uncertain?: boolean;
  drain?: (until: number, onTimeout?: () => void) => Promise<void>;
  stop: () => void;
  resume: () => Promise<AudioContextState>;
};

/** Keeper times use the page's monotonic epoch. Room tone retains the raw worklet clock. */
type PcmListener = (
  pcm: Float32Array,
  sampleRate: number,
  capturedAt: number,
) => void;
type PcmMessage = { pcm: Float32Array; capturedAt: number };
type GraphListener = (
  chunk: PcmMessage,
  rate: number,
  keeperAt: number | null,
  resumed: boolean,
) => void;
type Subscriber = "keeper" | "room-tone";

type SharedTap = {
  listeners: Set<GraphListener>;
  opened: Promise<OpenedGraph>;
  abandon: (() => void) | null;
};

type OpenedGraph = { ctx: AudioContext; close: () => void };

const sharedTaps = new WeakMap<MediaStream, SharedTap>();

function micTrack(stream: MediaStream): MediaStreamTrack | undefined {
  return stream.getAudioTracks?.()[0];
}

function openShared(
  stream: MediaStream,
  listeners: Set<GraphListener>,
  onBrowserClose: () => void,
  signal: AbortSignal,
) {
  return async (): Promise<OpenedGraph> => {
    let ctx: AudioContext | null = null;
    try {
      ctx = new AudioContext({ sampleRate: KEEPER_SAMPLE_RATE });
      const opened = ctx;
      signal.addEventListener("abort", () => {
        void opened.close().catch(() => undefined);
      });
      const clock = () => performance.timeOrigin + performance.now();
      let interruptedAt = Infinity;
      opened.onstatechange = () => {
        if (opened.state !== "running" && opened.state !== "closed") {
          interruptedAt = Math.min(interruptedAt, clock());
        }
        logMicEvent({
          event: "ctx-statechange",
          track: micTrack(stream),
          ctx: opened.state,
        });
        // A close seen here is the browser's (device loss, a system
        // interruption) unless our open failed; our own stop clears this
        // handler first. A closed context never runs again, so the next
        // subscriber must not join it.
        if (opened.state === "closed") {
          onBrowserClose();
        }
      };
      try {
        await ctx.resume();
      } catch {
        // Autoplay may block resume until a later gesture. A suspended context
        // yields no PCM, which the silent-PCM watchdog reports; Check mic retries.
      }
      await ctx.audioWorklet.addModule(keeperProcessorUrl);
      const source = ctx.createMediaStreamSource(stream);
      const node = new AudioWorkletNode(ctx, KEEPER_PROCESSOR_NAME);
      const silent = ctx.createGain();
      silent.gain.value = 0;
      // Date.now() in the worklet survives a busy page. Translate that stamp,
      // never delivery time, into the keeper gate's monotonic clock. A rollback
      // can make queued stamps indistinguishable from new ones until a FIFO reply.
      let offset = Math.floor(clock()) - Date.now();
      let fence = 0;
      let acknowledged = 0;
      node.port.onmessage = (
        ev: MessageEvent<PcmMessage | { fence: number }>,
      ) => {
        if ("fence" in ev.data) {
          if (ev.data.fence === fence) acknowledged = fence;
          return;
        }
        const before = clock();
        const wall = Date.now();
        const after = clock();
        if (wall + offset < before - 2 || wall + offset > after + 2) {
          offset = Math.floor(after) - wall;
          node.port.postMessage({ fence: ++fence });
        }
        const at = ev.data.capturedAt + offset;
        const keeperAt =
          acknowledged === fence && Number.isFinite(at) && at <= after + 2
            ? at
            : null;
        // A state event may overtake queued PCM. Let that tail through
        // before ending the file at the first block after the interruption.
        const resumed =
          opened.state === "running" &&
          keeperAt !== null &&
          keeperAt > interruptedAt;
        if (resumed) interruptedAt = Infinity;
        for (const listener of [...listeners]) {
          try {
            listener(ev.data, opened.sampleRate, keeperAt, resumed);
          } catch {
            // One subscriber's failure must not starve the keeper's PCM.
          }
        }
      };
      source.connect(node);
      node.connect(silent);
      source.connect(silent);
      silent.connect(ctx.destination);
      try {
        await ctx.resume();
      } catch {
        // Second chance; a still-suspended context is reported by the watchdog.
      }
      logMicEvent({
        event: "ctx-open",
        track: micTrack(stream),
        ctx: opened.state,
      });
      return {
        ctx: opened,
        close: () => {
          source.disconnect();
          node.port.onmessage = null;
          node.disconnect();
          silent.disconnect();
          opened.onstatechange = null;
          void opened.close().catch(() => undefined);
        },
      };
    } catch (err) {
      if (ctx) {
        void ctx.close().catch(() => undefined);
      }
      throw err;
    }
  };
}

function abandonable(
  opening: Promise<OpenedGraph>,
  listeners: Set<GraphListener>,
  signal: AbortSignal,
): Promise<OpenedGraph> {
  return Promise.race([
    opening,
    new Promise<never>((_, reject) => {
      signal.addEventListener("abort", () => {
        // The stuck open may still finish; it must feed nobody.
        listeners.clear();
        reject(new DOMException("Microphone reopened", "AbortError"));
      });
    }),
  ]);
}

/** Gives up on an open that has not settled; a healthy tap is left alone. */
export function dropPendingOpen(stream: MediaStream): void {
  sharedTaps.get(stream)?.abandon?.();
}

/**
 * Every subscriber of one stream shares a single 48 kHz context and worklet;
 * the context closes only when the last subscriber stops. A context the
 * browser closed is dropped from the share, so the next subscriber opens a
 * fresh one instead of joining a context that yields nothing.
 */
export async function subscribeMicPcm(
  stream: MediaStream,
  onPcm: PcmListener,
  who: Subscriber,
  onGap?: (from?: number, until?: number) => void,
): Promise<KeeperTap> {
  const requestedAt = performance.timeOrigin + performance.now();
  let shared = sharedTaps.get(stream);
  if (!shared) {
    const listeners = new Set<GraphListener>();
    const forget = () => {
      if (sharedTaps.get(stream) === created) {
        sharedTaps.delete(stream);
      }
    };
    const attempt = new AbortController();
    const opening = openShared(stream, listeners, forget, attempt.signal)();
    const created: SharedTap = {
      listeners,
      opened: abandonable(opening, listeners, attempt.signal),
      abandon: () => {
        forget();
        attempt.abort();
      },
    };
    created.opened.then(
      () => {
        created.abandon = null;
      },
      () => forget(),
    );
    sharedTaps.set(stream, created);
    shared = created;
  }
  const tap = shared;
  let through = -Infinity;
  const drains = new Set<() => void>();
  function checkDrains() {
    for (const check of drains) check();
  }
  let missing = false;
  const listener: GraphListener = (
    { pcm, capturedAt },
    rate,
    keeperAt,
    resumed,
  ) => {
    const at = who === "keeper" ? keeperAt : capturedAt;
    if (at === null || (who === "keeper" && at < through)) {
      if (!missing) onGap?.();
      missing = true;
      return;
    }
    missing = false;
    // The worklet posts an already captured block. No sample can belong
    // to an unmute or a new take that happens after the callback.
    const start = who === "keeper" ? at - (pcm.length * 1000) / rate : at;
    if (who === "keeper") {
      if (through === -Infinity && start > requestedAt + 1) {
        onGap?.(requestedAt, start);
      } else if (resumed && Number.isFinite(through) && start > through) {
        onGap?.(through, start);
      }
    }
    onPcm(pcm, rate, start);
    through = at;
    checkDrains();
  };
  tap.listeners.add(listener);
  logMicEvent({
    event: "tap-subscribe",
    track: micTrack(stream),
    subscribers: tap.listeners.size,
    who,
  });
  let graph: OpenedGraph;
  try {
    graph = await tap.opened;
  } catch (err) {
    tap.listeners.delete(listener);
    throw err;
  }
  let stopped = false;
  return {
    get uncertain() {
      return missing;
    },
    drain: async (until, onTimeout) => {
      if (through >= until || stopped) return;
      await new Promise<void>((resolve) => {
        function finish() {
          clearTimeout(timeout);
          drains.delete(check);
          resolve();
        }
        function check() {
          if (stopped || through >= until) finish();
        }
        const timeout = setTimeout(() => {
          finish();
          onTimeout?.();
        }, 500);
        drains.add(check);
      });
    },
    stop: () => {
      if (stopped) {
        return;
      }
      stopped = true;
      checkDrains();
      tap.listeners.delete(listener);
      logMicEvent({
        event: "tap-unsubscribe",
        track: micTrack(stream),
        subscribers: tap.listeners.size,
        who,
      });
      if (tap.listeners.size > 0) {
        return;
      }
      if (sharedTaps.get(stream) === tap) {
        sharedTaps.delete(stream);
      }
      graph.close();
      logMicEvent({ event: "ctx-close", track: micTrack(stream) });
    },
    resume: async () => {
      try {
        await graph.ctx.resume();
      } catch {
        // The returned state reports a context that stayed suspended.
      }
      if (graph.ctx.state === "closed" && sharedTaps.get(stream) === tap) {
        // A browser that closed the context without a statechange still must
        // not hand it to the next subscriber.
        sharedTaps.delete(stream);
      }
      return graph.ctx.state;
    },
  };
}

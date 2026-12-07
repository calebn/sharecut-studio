import { logMicEvent } from "../micDiagnostics";
import keeperProcessorSource from "./keeperProcessor.js?raw";
import keeperProcessorUrl from "./keeperProcessor.js?url";
import { KEEPER_SAMPLE_RATE } from "./pcm";

export const KEEPER_PROCESSOR_NAME = "sharecut-keeper";

export const KEEPER_PROCESSOR_SOURCE = keeperProcessorSource;

export type KeeperTap = {
  stop: () => void;
  resume: () => Promise<AudioContextState>;
};

type PcmListener = (pcm: Float32Array, sampleRate: number) => void;
type Subscriber = "keeper" | "room-tone";

type SharedTap = {
  listeners: Set<PcmListener>;
  opened: Promise<OpenedGraph>;
};

type OpenedGraph = { ctx: AudioContext; close: () => void };

const sharedTaps = new WeakMap<MediaStream, SharedTap>();

function micTrack(stream: MediaStream): MediaStreamTrack | undefined {
  return stream.getAudioTracks?.()[0];
}

function openShared(stream: MediaStream, listeners: Set<PcmListener>) {
  return async (): Promise<OpenedGraph> => {
    let ctx: AudioContext | null = null;
    try {
      ctx = new AudioContext({ sampleRate: KEEPER_SAMPLE_RATE });
      const opened = ctx;
      opened.onstatechange = () => {
        logMicEvent({
          event: "ctx-statechange",
          track: micTrack(stream),
          ctx: opened.state,
        });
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
      node.port.onmessage = (ev: MessageEvent<Float32Array>) => {
        for (const listener of [...listeners]) {
          try {
            listener(ev.data, opened.sampleRate);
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

/**
 * Every subscriber of one stream shares a single 48 kHz context and worklet;
 * the context closes only when the last subscriber stops.
 */
export async function subscribeMicPcm(
  stream: MediaStream,
  onPcm: PcmListener,
  who: Subscriber,
): Promise<KeeperTap> {
  let shared = sharedTaps.get(stream);
  if (!shared) {
    const listeners = new Set<PcmListener>();
    const created: SharedTap = {
      listeners,
      opened: openShared(stream, listeners)(),
    };
    created.opened.catch(() => {
      if (sharedTaps.get(stream) === created) {
        sharedTaps.delete(stream);
      }
    });
    sharedTaps.set(stream, created);
    shared = created;
  }
  const tap = shared;
  const listener: PcmListener = (pcm, rate) => onPcm(pcm, rate);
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
    stop: () => {
      if (stopped) {
        return;
      }
      stopped = true;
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
      return graph.ctx.state;
    },
  };
}

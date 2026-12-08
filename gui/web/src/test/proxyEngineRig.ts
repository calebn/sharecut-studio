import { vi } from "vitest";
import type { DecodedChunk } from "../audio/chunkSupplier";
import {
  type FetchChunk,
  ProxyEngine,
  type ProxyEngineEvents,
  type ProxyEngineOptions,
  type ProxyPlaybackSnapshot,
  type TrackInfo,
} from "../audio/proxyEngine";
import {
  type FakeCall,
  FakeSignedRateTransport,
} from "./fakeSignedRateTransport";
import { clipRow, descriptor, manifestOf } from "./proxyFixtures";

export const SR = 1000;
export const HOST: TrackInfo = { id: "host", gain_db: 0, muted: false };
export const GUEST: TrackInfo = { id: "guest", gain_db: 0, muted: false };
export const manifest = manifestOf({
  host: descriptor("hhhh", 4, 200, 4),
  guest: descriptor("gggg", 4, 200, 4),
});

export function snapshot(over: Partial<ProxyPlaybackSnapshot> = {}) {
  return {
    manifest,
    clipsByTrack: {
      host: [clipRow({ id: "a", source_end: 8, timeline_end: 8 })],
    },
    tracks: [HOST],
    volumeByTrack: {},
    durationSec: Number.POSITIVE_INFINITY,
    playUntilSec: null,
    ...over,
  } satisfies ProxyPlaybackSnapshot;
}

export function decoded(length = 4400): DecodedChunk {
  const data = new Float32Array(length);
  return { length, numberOfChannels: 1, getChannelData: () => data };
}

export function makeCtx(sampleRate = SR) {
  const listeners = new Set<() => void>();
  const ctx = {
    sampleRate,
    state: "running",
    currentTime: 0,
    destination: {},
    addEventListener: vi.fn((_type: string, listener: () => void) => {
      listeners.add(listener);
    }),
    removeEventListener: vi.fn((_type: string, listener: () => void) => {
      listeners.delete(listener);
    }),
    createGain: vi.fn(() => ({
      gain: { value: 1 },
      connect: vi.fn(),
      disconnect: vi.fn(),
    })),
    resume: vi.fn(async () => undefined),
    suspend: vi.fn(async () => undefined),
    close: vi.fn(async () => undefined),
  };
  return {
    ctx,
    audio: ctx as unknown as AudioContext,
    changeState: (state: string) => {
      ctx.state = state;
      for (const listener of listeners) listener();
    },
    listenerCount: () => listeners.size,
  };
}

export interface RigOptions {
  sampleRate?: number;
  throwOn?: readonly string[];
  events?: Partial<ProxyEngineEvents>;
  fetch?: FetchChunk;
  options?: ProxyEngineOptions;
}

export function rig(over: RigOptions = {}) {
  const c = makeCtx(over.sampleRate);
  const events: ProxyEngineEvents = {
    onFailure: vi.fn(),
    onEnded: vi.fn(),
    onSinkStopped: vi.fn(),
    onSystemPlay: vi.fn(),
    ...over.events,
  };
  const calls: FakeCall[] = [];
  const created: FakeSignedRateTransport[] = [];
  let open: () => void = () => {};
  let shut: (error: unknown) => void = () => {};
  const gate = new Promise<void>((resolve, reject) => {
    open = resolve;
    shut = reject;
  });
  const fetchChunk: FetchChunk =
    over.fetch ?? (async (ref) => new ArrayBuffer(ref.index + 1));
  const engine = new ProxyEngine(c.audio, fetchChunk, events, {
    decode: async () => decoded(),
    createTransport: (_ctx, ev) =>
      gate.then(() => {
        const t = new FakeSignedRateTransport(ev, calls);
        for (const op of over.throwOn ?? []) t.throwOn.add(op);
        created.push(t);
        return t;
      }),
    ...over.options,
  });
  return {
    ...c,
    engine,
    events,
    calls,
    created,
    shut,
    async up() {
      open();
      await engine.ready;
      return created[0] as FakeSignedRateTransport;
    },
  };
}

export function layoutOf(t: FakeSignedRateTransport, nth = 0) {
  const args = t.argsOf("setLayout", nth) as
    | [{ tracks: { id: string; segments: { id: number }[] }[] }]
    | undefined;
  return args?.[0].tracks ?? [];
}

export async function started(
  over: RigOptions = {},
  first: ProxyPlaybackSnapshot = snapshot(),
) {
  const r = rig(over);
  r.engine.setSnapshot(first);
  const t = await r.up();
  const ids = layoutOf(t).flatMap((track) => track.segments.map((s) => s.id));
  t.clear();
  return { ...r, t, ids };
}

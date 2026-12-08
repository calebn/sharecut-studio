import { vi } from "vitest";
import {
  ChunkSupplier,
  type ChunkSupplierOptions,
  type DecodedChunk,
  type SupplyFailure,
} from "../audio/chunkSupplier";
import type { SegmentSource, SegmentTable } from "../audio/proxyLayout";
import { chunkRefKey, type ImmutableChunkRef } from "../audio/proxyMath";

export const SR = 1000;
export const CH = 10000;
export const LAP = 100;

export function refOf(k: number): ImmutableChunkRef {
  return {
    kind: "track",
    artifactId: "host",
    hash: "h",
    index: k,
    url: `u${String(k)}`,
  };
}

export function segOf(
  id: number,
  k: number,
  over: Partial<SegmentSource> = {},
): SegmentSource {
  return {
    segmentId: id,
    trackId: "t",
    chunk: refOf(k),
    chunkKey: chunkRefKey(refOf(k)),
    startFrame: k * CH,
    endFrame: (k + 1) * CH,
    pcmStartFrame: k * CH - LAP,
    ...over,
  };
}

export function tableOf(...segs: SegmentSource[]): SegmentTable {
  return new Map(segs.map((s) => [s.segmentId, s]));
}

export function chunkTable(count: number): SegmentTable {
  return tableOf(...Array.from({ length: count }, (_, k) => segOf(k + 1, k)));
}

export function decodedOf(
  k: number,
  length = CH + 2 * LAP,
  channels = 1,
): DecodedChunk & { data: Float32Array[] } {
  const data = Array.from({ length: channels }, (_, c) =>
    Float32Array.from({ length }, (_, i) => k * CH - LAP + i + c * 0.5),
  );
  return {
    length,
    numberOfChannels: channels,
    getChannelData: (c) => data[c] as Float32Array,
    data,
  };
}

export interface FetchCall {
  ref: ImmutableChunkRef;
  done: boolean;
  resolve: () => void;
  reject: (error: unknown) => void;
}

export interface LoadCall {
  id: number;
  start: number;
  channels: Float32Array[];
}

export interface HarnessOptions {
  options?: ChunkSupplierOptions;
  table?: SegmentTable;
  length?: number;
  channels?: number;
}

export function harness(opts: HarnessOptions = {}) {
  const fetches: FetchCall[] = [];
  const loads: LoadCall[] = [];
  const failures: SupplyFailure[] = [];
  const diagnostics: { kind: string; frames?: number; attempt?: number }[] = [];
  const decodes: number[] = [];
  const reported: unknown[] = [];
  const timers: number[] = [];
  const decoded = new Map<number, ReturnType<typeof decodedOf>>();
  const state = {
    p: { frame: 0, rate: 1, sounding: true },
    decodeFails: new Set<number>(),
    loadThrows: false,
    loadCalls: 0,
    failureThrows: null as unknown,
    diagnosticThrows: null as unknown,
    playheadThrows: null as unknown,
    clock: 0,
    asking: null as null | { dir: 1 | -1; ids: number[] },
  };
  let table = opts.table ?? chunkTable(6);
  const supplier = new ChunkSupplier(
    {
      fetchChunk: (ref) =>
        new Promise<ArrayBuffer>((resolve, reject) => {
          const call: FetchCall = {
            ref,
            done: false,
            resolve: () => {
              call.done = true;
              resolve(new ArrayBuffer(ref.index + 1));
            },
            reject: (error) => {
              call.done = true;
              reject(error);
            },
          };
          fetches.push(call);
        }),
      decode: async (bytes) => {
        const k = bytes.byteLength - 1;
        decodes.push(k);
        if (state.decodeFails.has(k)) throw new Error("bad audio");
        const chunk = decodedOf(k, opts.length, opts.channels);
        decoded.set(k, chunk);
        return chunk;
      },
      load: (id, start, channels) => {
        state.loadCalls += 1;
        if (state.loadThrows) throw new Error("port closed");
        loads.push({ id, start, channels });
      },
      playhead: () => {
        if (state.playheadThrows !== null) {
          const error = state.playheadThrows;
          state.playheadThrows = null;
          throw error;
        }
        return state.p;
      },
      sampleRate: SR,
      reportError: (error) => reported.push(error),
      setTimer: (fn, ms) => {
        timers.push(ms);
        return setTimeout(fn, ms);
      },
      clearTimer: (handle) => clearTimeout(handle as number),
    },
    {
      onFailure: (f) => {
        failures.push(f);
        if (state.failureThrows !== null) throw state.failureThrows;
      },
      onDiagnostic: (d) => {
        diagnostics.push(d);
        if (state.diagnosticThrows !== null && d.kind === "retry")
          throw state.diagnosticThrows;
      },
    },
    opts.options,
  );
  supplier.setTable(table);

  const flush = async () => {
    await vi.advanceTimersByTimeAsync(0);
  };
  const rangesOf = (ids: number[]) =>
    ids.map((id) => {
      const s = table.get(id) as SegmentSource;
      return { segmentId: id, lo: s.startFrame, hi: s.endFrame };
    });
  const h = {
    supplier,
    fetches,
    loads,
    failures,
    diagnostics,
    decodes,
    decoded,
    reported,
    timers,
    state,
    flush,
    setTable(next: SegmentTable) {
      table = next;
      supplier.setTable(next);
    },
    fetched: () => fetches.map((f) => f.ref.index),
    open: (k: number) => fetches.filter((f) => f.ref.index === k && !f.done),
    need(dir: 1 | -1, ...ids: number[]) {
      supplier.onNeed({ dir, ranges: rangesOf(ids) });
    },
    async resolve(k: number) {
      h.open(k)[0]?.resolve();
      await flush();
    },
    async fail(k: number, error: unknown = new Error("network")) {
      h.open(k)[0]?.reject(error);
      await flush();
    },
    async advance(ms: number) {
      for (let spent = 0; spent < ms; spent += 100) {
        state.p = {
          ...state.p,
          frame: state.p.frame + (state.p.sounding ? state.p.rate * 100 : 0),
        };
        state.clock += 100;
        if (state.asking && state.clock % 2000 === 0)
          h.need(state.asking.dir, ...state.asking.ids);
        await vi.advanceTimersByTimeAsync(100);
      }
    },
    keepAsking(dir: 1 | -1, ...ids: number[]) {
      state.asking = { dir, ids };
    },
  };
  return h;
}

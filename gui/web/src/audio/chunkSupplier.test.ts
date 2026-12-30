import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  CH,
  chunkTable,
  harness,
  LAP,
  SR,
  segOf,
  tableOf,
} from "../test/chunkSupplierHarness";

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("ChunkSupplier ordering", () => {
  it("serves the chunk under the playhead first and then outward in the travel direction", async () => {
    const h = harness({ options: { maxConcurrent: 1 } });
    h.state.p.frame = 2.5 * CH;
    h.need(1, 1, 2, 3, 4, 5, 6);
    for (let i = 0; i < 6; i++) {
      await h.flush();
      const next = h.fetches.find((f) => !f.done);
      next?.resolve();
      await h.flush();
    }
    expect(h.fetched()).toEqual([2, 3, 4, 5, 1, 0]);
  });

  it("mirrors the order when travelling backward", async () => {
    const h = harness({ options: { maxConcurrent: 1 } });
    h.state.p = { frame: 2.5 * CH, rate: -1, sounding: true };
    h.need(-1, 1, 2, 3, 4, 5);
    for (let i = 0; i < 5; i++) {
      await h.flush();
      h.fetches.find((f) => !f.done)?.resolve();
      await h.flush();
    }
    expect(h.fetched()).toEqual([2, 1, 0, 3, 4]);
  });

  it("re-scores the queue at the playhead as it is when a slot frees up", async () => {
    const h = harness({ options: { maxConcurrent: 1 } });
    h.state.p.frame = 2.5 * CH;
    h.need(1, 1, 2, 3, 4, 5);
    await h.flush();
    expect(h.fetched()).toEqual([2]);
    h.state.p.frame = 4.5 * CH;
    await h.resolve(2);
    expect(h.fetched()).toEqual([2, 4]);
  });

  it("does not assume the ranges arrive in ascending order", async () => {
    const h = harness({ options: { maxConcurrent: 1 } });
    h.state.p.frame = 0.5 * CH;
    h.need(1, 5, 3, 1, 4);
    await h.flush();
    expect(h.fetched()).toEqual([0]);
    await h.resolve(0);
    expect(h.fetched()).toEqual([0, 2]);
  });

  it("starts no more than maxConcurrent fetches", async () => {
    const h = harness();
    h.need(1, 1, 2, 3, 4, 5);
    await h.flush();
    expect(h.fetched()).toEqual([0, 1, 2]);
    await h.resolve(1);
    expect(h.fetched()).toEqual([0, 1, 2, 3]);
  });

  it("adds no forward work when the direction turns backward", async () => {
    const h = harness({
      options: { maxConcurrent: 1 },
      table: chunkTable(40),
    });
    h.state.p.frame = 20.5 * CH;
    h.need(1, 21, 22, 32);
    await h.flush();
    expect(h.fetched()).toEqual([20]);
    h.state.p = { frame: 20.5 * CH, rate: -1, sounding: true };
    h.need(-1, 20);
    await h.resolve(20);
    await h.resolve(19);
    await h.flush();
    expect(h.fetched()).toEqual([20, 19]);
  });

  it("still serves the core's behind band under the current direction", async () => {
    const h = harness({
      options: { maxConcurrent: 1 },
      table: chunkTable(40),
    });
    h.state.p = { frame: 20.5 * CH, rate: -1, sounding: true };
    h.need(-1, 20, 22);
    await h.flush();
    await h.resolve(19);
    await h.resolve(21);
    await h.flush();
    expect(h.fetched()).toEqual([19, 21]);
  });

  it("adds no reverse work when the direction turns forward", async () => {
    const h = harness({
      options: { maxConcurrent: 1 },
      table: chunkTable(40),
    });
    h.state.p = { frame: 20.5 * CH, rate: -1, sounding: true };
    h.need(-1, 21, 20, 19);
    await h.flush();
    expect(h.fetched()).toEqual([20]);
    h.state.p = { frame: 20.5 * CH, rate: 1, sounding: true };
    h.need(1, 21);
    await h.resolve(20);
    await h.flush();
    expect(h.fetched()).toEqual([20]);
  });

  it("does not fetch a chunk that lies wholly beyond the planning window", async () => {
    const h = harness({ table: chunkTable(40) });
    h.state.p.frame = 0;
    h.need(1, 1, 2, 30);
    await h.flush();
    expect(h.fetched()).toEqual([0, 1]);
  });

  it("ignores a segment that is not in the table", async () => {
    const h = harness();
    h.supplier.onNeed({ dir: 1, ranges: [{ segmentId: 99, lo: 0, hi: 10 }] });
    await h.flush();
    expect(h.fetches).toHaveLength(0);
  });
});

describe("ChunkSupplier supply", () => {
  it("fetches and decodes a shared chunk once and loads each segment", async () => {
    const half = CH / 2;
    const table = tableOf(
      segOf(1, 0, { endFrame: half }),
      segOf(2, 0, { startFrame: half, endFrame: CH }),
    );
    const h = harness({ table });
    h.need(1, 1, 2);
    await h.flush();
    expect(h.fetches).toHaveLength(1);
    await h.resolve(0);
    expect(h.decodes).toEqual([0]);
    expect(h.loads.map((l) => [l.id, l.start, l.channels[0]?.length])).toEqual([
      [1, 0, half],
      [2, half, half],
    ]);
  });

  it("loads exactly the span, from the right place in the decoded audio", async () => {
    const h = harness();
    h.need(1, 2);
    await h.flush();
    await h.resolve(1);
    const load = h.loads[0];
    expect(load?.start).toBe(CH);
    expect(load?.channels).toHaveLength(1);
    const ch = load?.channels[0] as Float32Array;
    expect(ch).toHaveLength(CH);
    expect(ch[0]).toBe(CH);
    expect(ch[CH - 1]).toBe(2 * CH - 1);
  });

  it("loads both channels of a two-channel decode", async () => {
    const h = harness({ channels: 2 });
    h.need(1, 1);
    await h.flush();
    await h.resolve(0);
    const load = h.loads[0];
    expect(load?.channels).toHaveLength(2);
    expect(load?.channels[0]).toHaveLength(CH);
    const left = load?.channels[0] as Float32Array;
    const right = load?.channels[1] as Float32Array;
    expect(right[0]).toBe((left[0] as number) + 0.5);
  });

  it("does not refetch when the core repeats a need while the fetch is in flight", async () => {
    const h = harness();
    h.need(1, 1);
    await h.flush();
    await h.advance(2000);
    h.need(1, 1);
    h.need(1, 1);
    await h.flush();
    expect(h.fetches).toHaveLength(1);
    await h.resolve(0);
    expect(h.loads).toHaveLength(1);
  });

  it("answers a repeated need from the cache synchronously", async () => {
    const h = harness();
    h.need(1, 1);
    await h.flush();
    await h.resolve(0);
    expect(h.loads).toHaveLength(1);
    h.need(1, 1);
    expect(h.loads).toHaveLength(2);
    expect(h.fetches).toHaveLength(1);
  });

  it("keeps the newest chunks and evicts by count", async () => {
    const h = harness({ options: { lruChunks: 2 } });
    for (const id of [1, 2, 3]) {
      h.need(1, id);
      await h.flush();
      await h.resolve(id - 1);
    }
    h.need(1, 3);
    h.need(1, 2);
    expect(h.fetches).toHaveLength(3);
    h.need(1, 1);
    await h.flush();
    expect(h.fetches).toHaveLength(4);
  });

  it("evicts by decoded bytes but always keeps the newest chunk", async () => {
    const h = harness({ options: { lruBytes: 1 } });
    for (const id of [1, 2]) {
      h.need(1, id);
      await h.flush();
      await h.resolve(id - 1);
    }
    h.need(1, 2);
    expect(h.fetches).toHaveLength(2);
    h.need(1, 1);
    await h.flush();
    expect(h.fetches).toHaveLength(3);
  });

  it("copies before loading so the cached chunk keeps its samples", async () => {
    const h = harness();
    h.need(1, 1);
    await h.flush();
    await h.resolve(0);
    const load = h.loads[0];
    const source = h.decoded.get(0)?.data[0] as Float32Array;
    const sent = load?.channels[0] as Float32Array;
    expect(sent.buffer).not.toBe(source.buffer);
    expect(sent.buffer.byteLength).toBe(sent.byteLength);
    structuredClone(sent, { transfer: [sent.buffer] });
    expect(sent.byteLength).toBe(0);
    expect(source.byteLength).toBeGreaterThan(0);
    expect(source[LAP]).toBe(0);
    h.need(1, 1);
    expect(h.loads[1]?.channels[0]?.[0]).toBe(0);
  });

  it("passes up to two channels", async () => {
    for (const [n, expected] of [
      [1, 1],
      [2, 2],
      [6, 2],
    ] as const) {
      const h = harness({ channels: n });
      h.need(1, 1);
      await h.flush();
      await h.resolve(0);
      expect(h.loads[0]?.channels).toHaveLength(expected);
    }
  });

  it("reports a load that throws once and stops re-serving it", async () => {
    const h = harness();
    h.state.loadThrows = true;
    h.need(1, 1, 2);
    await h.flush();
    await h.resolve(0);
    await h.resolve(1);
    expect(h.failures).toHaveLength(2);
    expect(h.failures.map((f) => f.kind)).toEqual(["load", "load"]);
    expect(h.failures.map((f) => f.segmentIds)).toEqual([[1], [2]]);
    expect(String(h.failures[0]?.error)).toBe("Error: port closed");
    expect(h.reported).toEqual([]);
    const calls = h.state.loadCalls;
    h.need(1, 1, 2);
    await h.flush();
    expect(h.state.loadCalls).toBe(calls);
    expect(h.fetches).toHaveLength(2);
    expect(h.failures).toHaveLength(2);
    h.supplier.reset();
    h.need(1, 1);
    await h.flush();
    expect(h.fetches).toHaveLength(3);
  });

  it("pads a short decode within the tolerance and says so", async () => {
    const h = harness({ length: CH + LAP - 50 });
    h.need(1, 1);
    await h.flush();
    await h.resolve(0);
    const ch = h.loads[0]?.channels[0] as Float32Array;
    expect(ch).toHaveLength(CH);
    expect(Array.from(ch.slice(CH - 50))).toEqual(new Array(50).fill(0));
    expect(ch[CH - 51]).not.toBe(0);
    expect(h.diagnostics).toContainEqual({
      kind: "padded",
      ref: expect.anything(),
      frames: 50,
    });
    expect(h.failures).toEqual([]);
  });

  it("fails once for a decode that is short by more than the tolerance", async () => {
    const h = harness({ length: CH / 2 });
    h.need(1, 1);
    await h.flush();
    await h.resolve(0);
    expect(h.loads).toEqual([]);
    expect(h.failures).toHaveLength(1);
    expect(h.failures[0]).toMatchObject({ kind: "short", segmentIds: [1] });
    h.need(1, 1);
    await h.flush();
    expect(h.fetches).toHaveLength(1);
    expect(h.failures).toHaveLength(1);
  });

  it("fails a decode error at once, however far ahead", async () => {
    const h = harness();
    h.state.decodeFails.add(3);
    h.need(1, 4);
    await h.flush();
    await h.resolve(3);
    expect(h.failures).toHaveLength(1);
    expect(h.failures[0]).toMatchObject({
      kind: "decode",
      attempts: 1,
      segmentIds: [4],
    });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("reports the over-budget eviction as a diagnostic and frees nothing", async () => {
    const h = harness();
    h.supplier.onEvicted({
      type: "evicted",
      keys: [{ segmentId: 1, startFrame: 0 }],
      bytes: 123,
      overBudget: true,
    });
    h.supplier.onEvicted({
      type: "evicted",
      keys: [],
      bytes: 5,
      overBudget: false,
    });
    expect(h.diagnostics).toEqual([{ kind: "over-budget", bytes: 123 }]);
  });
});

describe("ChunkSupplier table changes", () => {
  it("caches a chunk that finishes after the table changed and loads only live rows", async () => {
    const h = harness();
    h.need(1, 1, 2);
    await h.flush();
    h.setTable(tableOf(segOf(2, 1), segOf(10, 0, { startFrame: 5 })));
    await h.resolve(0);
    await h.resolve(1);
    expect(h.loads.map((l) => l.id)).toEqual([2]);
    expect(h.failures).toEqual([]);
    h.need(1, 10);
    expect(h.loads.map((l) => l.id)).toEqual([2, 10]);
    expect(h.fetches).toHaveLength(2);
  });

  it("keeps a failure for rows that survive the relayout", async () => {
    const h = harness();
    h.state.p.frame = 0.5 * CH;
    h.need(1, 1);
    await h.flush();
    h.supplier.setTable(chunkTable(6));
    await h.fail(0);
    expect(h.failures).toHaveLength(1);
    expect(h.failures[0]).toMatchObject({ kind: "fetch", segmentIds: [1] });
  });

  it("drops the failure of a fetch whose rows the relayout removed", async () => {
    const h = harness();
    h.state.p.frame = 0.5 * CH;
    h.need(1, 1);
    await h.flush();
    h.supplier.setTable(tableOf(segOf(2, 1)));
    await h.fail(0);
    expect(h.failures).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
    await h.advance(5000);
    expect(h.fetches).toHaveLength(1);
    h.setTable(tableOf(segOf(10, 0)));
    h.need(1, 10);
    await h.flush();
    expect(h.fetches).toHaveLength(2);
  });

  it("keeps a pending retry across a relayout that keeps its rows", async () => {
    const h = harness();
    h.need(1, 6);
    await h.flush();
    await h.fail(5);
    expect(vi.getTimerCount()).toBe(1);
    h.supplier.setTable(chunkTable(6));
    expect(vi.getTimerCount()).toBe(1);
    await vi.advanceTimersByTimeAsync(1000);
    expect(h.fetches).toHaveLength(2);
    await h.fail(5);
    expect(h.timers).toEqual([1000, 2000]);
    expect(h.diagnostics.filter((d) => d.kind === "retry")).toEqual([
      { kind: "retry", ref: expect.anything(), attempt: 1 },
      { kind: "retry", ref: expect.anything(), attempt: 2 },
    ]);
  });

  it("keeps a pending retry across a reset", async () => {
    const h = harness();
    h.need(1, 6);
    await h.flush();
    await h.fail(5);
    h.supplier.reset();
    expect(vi.getTimerCount()).toBe(1);
    await vi.advanceTimersByTimeAsync(1000);
    expect(h.fetches).toHaveLength(2);
  });

  it("cancels a pending retry when the relayout removes its rows", async () => {
    const h = harness();
    h.need(1, 6);
    await h.flush();
    await h.fail(5);
    expect(vi.getTimerCount()).toBe(1);
    h.supplier.setTable(chunkTable(5));
    expect(vi.getTimerCount()).toBe(0);
    await vi.advanceTimersByTimeAsync(5000);
    expect(h.fetches).toHaveLength(1);
  });

  it("clears every timer and ignores late results after dispose", async () => {
    const h = harness();
    h.need(1, 6);
    h.need(1, 1);
    await h.flush();
    await h.fail(5);
    expect(vi.getTimerCount()).toBe(1);
    h.supplier.dispose();
    expect(vi.getTimerCount()).toBe(0);
    await h.resolve(0);
    expect(h.loads).toEqual([]);
    h.need(1, 1);
    await h.flush();
    expect(h.fetches).toHaveLength(2);
  });
});

describe("ChunkSupplier retry and give-up", () => {
  function far() {
    const h = harness({ table: tableOf(segOf(1, 10)) });
    h.state.p.frame = 5 * CH;
    h.keepAsking(1, 1);
    return h;
  }

  it("retries after 1, 2, 4, 8, 16 and then 30 seconds with no attempt cap while far from the playhead", async () => {
    const h = far();
    h.state.p.rate = 0;
    h.need(1, 1);
    await h.flush();
    const seen: number[] = [];
    for (let i = 0; i < 7; i++) {
      const count = h.fetches.length;
      await h.fail(10);
      const started = h.state.clock;
      let waited = 0;
      while (h.fetches.length === count && waited < 40000) {
        await h.advance(100);
        waited += 100;
      }
      seen.push(h.state.clock - started);
    }
    expect(seen).toEqual([1000, 2000, 4000, 8000, 16000, 30000, 30000]);
    expect(h.failures).toEqual([]);
    expect(h.diagnostics.filter((d) => d.kind === "retry")).toHaveLength(7);
  });

  it("gives up when the span is five seconds from sounding, and retries until then", async () => {
    const h = harness({ table: tableOf(segOf(1, 0, { startFrame: 8000 })) });
    h.keepAsking(1, 1);
    h.need(1, 1);
    await h.flush();
    await h.fail(0);
    await h.advance(1000);
    expect(h.fetches).toHaveLength(2);
    await h.fail(0);
    await h.advance(2000);
    expect(h.fetches).toHaveLength(3);
    expect(h.failures).toEqual([]);
    await h.fail(0);
    expect(h.failures).toHaveLength(1);
    expect(h.failures[0]).toMatchObject({ kind: "fetch", attempts: 3 });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("halves the lead at twice the rate", async () => {
    const h = harness({ table: tableOf(segOf(1, 0, { startFrame: 16000 })) });
    h.state.p.rate = 2;
    h.keepAsking(1, 1);
    h.need(1, 1);
    await h.flush();
    await h.fail(0);
    await h.advance(1000);
    expect(h.fetches).toHaveLength(2);
    await h.fail(0);
    await h.advance(2000);
    expect(h.fetches).toHaveLength(3);
    await h.fail(0);
    expect(h.failures).toHaveLength(1);
  });

  it("mirrors the lead when the playhead runs backward", async () => {
    const h = harness({ table: tableOf(segOf(1, 0, { endFrame: 12000 })) });
    h.state.p = { frame: 20000, rate: -1, sounding: true };
    h.keepAsking(-1, 1);
    h.need(-1, 1);
    await h.flush();
    await h.fail(0);
    await h.advance(1000);
    await h.fail(0);
    await h.advance(2000);
    expect(h.fetches).toHaveLength(3);
    await h.fail(0);
    expect(h.failures).toHaveLength(1);
  });

  it("gives up at once on a failure inside the window the playhead is in", async () => {
    const h = harness();
    h.state.p.frame = 0.5 * CH;
    h.need(1, 1);
    await h.flush();
    await h.fail(0, new Error("offline"));
    expect(h.failures).toHaveLength(1);
    expect(h.failures[0]).toMatchObject({ kind: "fetch", attempts: 1 });
    expect(String(h.failures[0]?.error)).toBe("Error: offline");
    expect(vi.getTimerCount()).toBe(0);
  });

  it("gives up on a starved report that lands in a failing span", async () => {
    const h = far();
    h.need(1, 1);
    await h.flush();
    await h.fail(10);
    h.supplier.onStarved({ trackId: "t", frame: 10 * CH + 5 });
    expect(h.failures).toHaveLength(1);
    expect(h.failures[0]).toMatchObject({ kind: "fetch", segmentIds: [1] });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("does not give up on an unrelated starved report or one with nothing failing", async () => {
    const h = far();
    h.supplier.onStarved({ trackId: "t", frame: 10 * CH + 5 });
    h.need(1, 1);
    await h.flush();
    h.supplier.onStarved({ trackId: "t", frame: 10 * CH + 5 });
    await h.fail(10);
    h.supplier.onStarved({ trackId: "other", frame: 10 * CH + 5 });
    h.supplier.onStarved({ trackId: "t", frame: 3 * CH });
    expect(h.failures).toEqual([]);
  });

  it("reports a failure once and ignores the key until reset", async () => {
    const h = harness();
    h.state.p.frame = 0.5 * CH;
    h.need(1, 1);
    await h.flush();
    await h.fail(0);
    h.need(1, 1);
    h.need(1, 1);
    await h.flush();
    expect(h.fetches).toHaveLength(1);
    expect(h.failures).toHaveLength(1);
    h.supplier.reset();
    h.need(1, 1);
    await h.flush();
    expect(h.fetches).toHaveLength(2);
    await h.resolve(0);
    expect(h.loads).toHaveLength(1);
  });

  it("neither retries nor reports while the transport is not sounding", async () => {
    const h = far();
    h.state.asking = null;
    h.state.p.sounding = false;
    h.need(1, 1);
    await h.flush();
    await h.fail(10);
    expect(h.failures).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
    await h.advance(20000);
    expect(h.fetches).toHaveLength(1);
  });

  it("drops a retry that wakes after playback stopped and starts fresh on the next need", async () => {
    const h = harness({ table: tableOf(segOf(1, 10)) });
    h.state.p.frame = 5 * CH;
    h.need(1, 1);
    await h.flush();
    await h.fail(10);
    h.state.p.sounding = false;
    await h.advance(1500);
    expect(h.fetches).toHaveLength(1);
    expect(h.failures).toEqual([]);
    h.state.p.sounding = true;
    h.need(1, 1);
    await h.flush();
    expect(h.fetches).toHaveLength(2);
  });

  it("drops a retry that nobody has asked for in four seconds", async () => {
    const h = harness({ table: tableOf(segOf(1, 10)) });
    h.state.p.frame = 5 * CH;
    h.need(1, 1);
    await h.flush();
    await h.fail(10);
    await h.advance(1000);
    await h.fail(10);
    await h.advance(2000);
    expect(h.fetches).toHaveLength(3);
    await h.fail(10);
    await h.advance(4000);
    expect(h.fetches).toHaveLength(3);
    expect(h.failures).toEqual([]);
  });

  it("keeps retrying while the core keeps asking", async () => {
    const h = harness({ table: tableOf(segOf(1, 10)) });
    h.state.p.frame = 5 * CH;
    h.keepAsking(1, 1);
    h.need(1, 1);
    await h.flush();
    await h.fail(10);
    await h.advance(1000);
    await h.fail(10);
    await h.advance(2000);
    await h.fail(10);
    await h.advance(4000);
    expect(h.fetches).toHaveLength(4);
  });

  it("loads once a retry succeeds and leaves nothing armed", async () => {
    const h = far();
    h.need(1, 1);
    await h.flush();
    await h.fail(10);
    await h.advance(1000);
    await h.resolve(10);
    expect(h.loads).toHaveLength(1);
    expect(h.failures).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("ChunkSupplier padding tolerance option", () => {
  it("honours padToleranceSec", async () => {
    const h = harness({
      length: CH + LAP - 200,
      options: { padToleranceSec: 0.3 },
    });
    h.need(1, 1);
    await h.flush();
    await h.resolve(0);
    expect(h.loads[0]?.channels[0]).toHaveLength(CH);
    expect(h.failures).toEqual([]);
    expect(SR).toBe(1000);
  });
});

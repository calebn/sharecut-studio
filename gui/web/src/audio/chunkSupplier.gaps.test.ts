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

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

const farSpan = (id: number, k: number, at: number) =>
  segOf(id, k, {
    startFrame: at,
    endFrame: at + CH,
    pcmStartFrame: at - LAP,
  });

describe("planning", () => {
  it("keeps a job queued forward when it is needed again in reverse", async () => {
    const h = harness({ options: { maxConcurrent: 1 }, table: chunkTable(40) });
    h.state.p = { frame: 20.5 * CH, rate: 1, sounding: true };
    h.need(1, 21, 23);
    await h.flush();
    expect(h.fetched()).toEqual([20]);
    h.state.p = { frame: 20.5 * CH, rate: -1, sounding: true };
    h.need(-1, 23);
    await h.resolve(20);
    expect(h.fetched()).toEqual([20, 22]);
  });

  it("drops a queued job nobody asked for in four seconds when it is picked", async () => {
    const h = harness({ options: { maxConcurrent: 1 } });
    h.need(1, 1, 2);
    await h.flush();
    await vi.advanceTimersByTimeAsync(5000);
    await h.resolve(0);
    expect(h.fetched()).toEqual([0]);
  });

  it("plans 150 seconds back while playing in reverse", async () => {
    const h = harness({ table: chunkTable(20) });
    h.state.p = { frame: 19.5 * CH, rate: -1, sounding: true };
    h.need(-1, 11);
    await h.flush();
    expect(h.fetched()).toEqual([10]);
  });

  it("keeps a chunk used at two timeline positions when one span is in the window", async () => {
    const h = harness({
      table: tableOf(segOf(1, 0), farSpan(2, 0, 200 * SR)),
    });
    h.need(1, 2, 1);
    await h.flush();
    expect(h.fetched()).toEqual([0]);
  });

  it("scores a chunk used at two positions by its nearest span", async () => {
    const h = harness({
      options: { maxConcurrent: 1 },
      table: tableOf(
        segOf(1, 0),
        segOf(2, 3),
        farSpan(3, 5, CH),
        farSpan(4, 5, 8 * CH),
      ),
    });
    h.need(1, 1);
    await h.flush();
    h.need(1, 2, 3, 4);
    await h.resolve(0);
    expect(h.fetched()).toEqual([0, 5]);
  });
});

describe("cache", () => {
  it("refreshes recency on a cache hit", async () => {
    const h = harness({ options: { lruChunks: 2 } });
    for (const id of [1, 2]) {
      h.need(1, id);
      await h.flush();
      await h.resolve(id - 1);
    }
    h.need(1, 1);
    h.need(1, 3);
    await h.flush();
    await h.resolve(2);
    const before = h.fetches.length;
    h.need(1, 1);
    await h.flush();
    expect(h.fetches.length).toBe(before);
  });

  it("keeps exactly as many chunks as fit in the byte cap", async () => {
    const chunkBytes = (CH + 2 * LAP) * 4;
    const h = harness({ options: { lruBytes: 2 * chunkBytes } });
    for (const id of [1, 2, 3]) {
      h.need(1, id);
      await h.flush();
      await h.resolve(id - 1);
    }
    h.need(1, 2);
    expect(h.fetches).toHaveLength(3);
    h.need(1, 3);
    expect(h.fetches).toHaveLength(3);
    h.need(1, 1);
    await h.flush();
    expect(h.fetches).toHaveLength(4);
  });
});

describe("delivery", () => {
  it("loads the chunk-mates of a short segment and lists only the short one", async () => {
    const h = harness({
      table: tableOf(segOf(1, 0), segOf(2, 0, { endFrame: CH + 900 })),
    });
    h.need(1, 2, 1);
    await h.flush();
    await h.resolve(0);
    expect(h.loads.map((l) => l.id)).toEqual([1]);
    expect(h.failures).toHaveLength(1);
    expect(h.failures[0]?.kind).toBe("short");
    expect(h.failures[0]?.segmentIds).toEqual([2]);
  });

  it("does not let onFailure throw out of a synchronous cache hit", async () => {
    const h = harness();
    h.need(1, 1);
    await h.flush();
    await h.resolve(0);
    const boom = new Error("boom");
    h.setTable(tableOf(segOf(1, 0), segOf(9, 0, { endFrame: CH + 900 })));
    h.state.failureThrows = boom;
    expect(() => h.need(1, 9)).not.toThrow();
    expect(h.failures).toHaveLength(1);
    expect(h.reported).toEqual([boom]);
  });

  it("does not let onDiagnostic throw out of a synchronous cache hit", async () => {
    const h = harness();
    h.need(1, 1);
    await h.flush();
    await h.resolve(0);
    const boom = new Error("boom");
    h.setTable(tableOf(segOf(1, 0), segOf(9, 0, { endFrame: CH + 150 })));
    const kinds: string[] = [];
    h.diagnostics.push = (d) => {
      kinds.push(d.kind);
      throw boom;
    };
    expect(() => h.need(1, 9)).not.toThrow();
    expect(kinds).toContain("padded");
    expect(h.loads.map((l) => l.id)).toContain(9);
    expect(h.reported).toEqual([boom]);
  });
});

describe("failures that no longer matter", () => {
  it("does not report a failed fetch for a span behind the playhead going forward", async () => {
    const h = harness();
    h.state.p = { frame: 3.5 * CH, rate: 1, sounding: true };
    h.need(1, 1, 4);
    await h.flush();
    await h.fail(0);
    expect(h.failures).toEqual([]);
  });

  it("does not report a failed fetch for a span behind the playhead going backward", async () => {
    const h = harness();
    h.state.p = { frame: 0.5 * CH, rate: -1, sounding: true };
    h.need(-1, 4);
    await h.flush();
    await h.fail(3);
    expect(h.failures).toEqual([]);
  });

  it("does not report a decode failure after a relayout removed the rows", async () => {
    const h = harness();
    h.state.decodeFails.add(0);
    h.need(1, 1);
    await h.flush();
    h.setTable(tableOf(segOf(2, 1)));
    await h.resolve(0);
    expect(h.failures).toEqual([]);
  });

  it("reports once when starvation gives up while a retry is in flight", async () => {
    const h = harness();
    h.need(1, 3);
    await h.flush();
    await h.fail(2);
    expect(h.failures).toEqual([]);
    await vi.advanceTimersByTimeAsync(1000);
    expect(h.open(2)).toHaveLength(1);
    h.supplier.onStarved({ trackId: "t", frame: 2.5 * CH });
    expect(h.failures).toHaveLength(1);
    expect(h.failures[0]?.kind).toBe("fetch");
    h.state.p = { frame: 2.5 * CH, rate: 1, sounding: true };
    await h.fail(2);
    await vi.advanceTimersByTimeAsync(10000);
    expect(h.failures).toHaveLength(1);
  });
});

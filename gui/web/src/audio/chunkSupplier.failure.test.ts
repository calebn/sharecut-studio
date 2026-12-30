import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CH, harness, segOf, tableOf } from "../test/chunkSupplierHarness";
import { ApiError } from "../utils/apiError";

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("ChunkSupplier callback failures", () => {
  it("keeps pumping when onFailure throws and reports the error once", async () => {
    const boom = new Error("listener broke");
    const h = harness({ options: { maxConcurrent: 1 } });
    h.state.p.frame = 0.5 * CH;
    h.need(1, 1, 2);
    await h.flush();
    expect(h.fetched()).toEqual([0]);
    h.state.failureThrows = boom;
    await h.fail(0);
    expect(h.failures).toHaveLength(1);
    expect(h.reported).toEqual([boom]);
    expect(h.fetched()).toEqual([0, 1]);
  });

  it("keeps the retry armed when onDiagnostic throws", async () => {
    const boom = new Error("diagnostic broke");
    const h = harness({ table: tableOf(segOf(1, 10)) });
    h.state.p.frame = 5 * CH;
    h.state.diagnosticThrows = boom;
    h.need(1, 1);
    await h.flush();
    await h.fail(10);
    expect(h.reported).toEqual([boom]);
    expect(vi.getTimerCount()).toBe(1);
    await vi.advanceTimersByTimeAsync(1000);
    expect(h.fetches).toHaveLength(2);
  });

  it("starts the next job when the playhead throws while a fetch fails", async () => {
    const boom = new Error("playhead broke");
    const h = harness({ options: { maxConcurrent: 1 } });
    h.state.p.frame = 0.5 * CH;
    h.need(1, 1, 2);
    await h.flush();
    h.state.playheadThrows = boom;
    await h.fail(0);
    expect(h.reported).toEqual([boom]);
    expect(h.fetched()).toEqual([0, 1]);
    h.need(1, 1);
    await h.resolve(1);
    expect(h.fetched()).toEqual([0, 1, 0]);
  });
});

describe("ChunkSupplier starve over a queued job", () => {
  function twoFar() {
    const h = harness({
      options: { maxConcurrent: 1 },
      table: tableOf(segOf(1, 10), segOf(2, 11)),
    });
    h.state.p.frame = 5 * CH;
    return h;
  }

  it("gives up a retry that is back in the queue waiting for a slot", async () => {
    const h = twoFar();
    h.need(1, 1, 2);
    await h.flush();
    expect(h.fetched()).toEqual([10]);
    await h.fail(10);
    expect(h.fetched()).toEqual([10, 11]);
    await vi.advanceTimersByTimeAsync(1000);
    expect(h.fetched()).toEqual([10, 11]);
    h.supplier.onStarved({ trackId: "t", frame: 10 * CH + 5 });
    expect(h.failures).toHaveLength(1);
    expect(h.failures[0]).toMatchObject({ kind: "fetch", segmentIds: [1] });
    await h.resolve(11);
    await vi.advanceTimersByTimeAsync(5000);
    expect(h.fetched()).toEqual([10, 11]);
  });

  it("leaves a first-attempt queued job alone", async () => {
    const h = twoFar();
    h.need(1, 1, 2);
    await h.flush();
    h.supplier.onStarved({ trackId: "t", frame: 11 * CH + 5 });
    expect(h.failures).toEqual([]);
    await h.resolve(10);
    expect(h.fetched()).toEqual([10, 11]);
  });
});

describe("ChunkSupplier retry wait clamp", () => {
  it("shortens the wait so the give-up point is not overshot", async () => {
    const h = harness({
      options: { backoffSec: [1, 4] },
      table: tableOf(segOf(1, 0, { startFrame: 7500 })),
    });
    h.need(1, 1);
    await h.flush();
    await h.fail(0);
    await h.advance(1000);
    expect(h.fetches).toHaveLength(2);
    await h.fail(0);
    expect(h.timers).toEqual([1000, 1500]);
    await h.advance(1400);
    expect(h.fetches).toHaveLength(2);
    await h.advance(100);
    expect(h.fetches).toHaveLength(3);
    expect(h.failures).toEqual([]);
    await h.fail(0);
    expect(h.failures).toHaveLength(1);
    expect(h.failures[0]).toMatchObject({ kind: "fetch", attempts: 3 });
    expect(h.state.clock).toBe(2500);
  });
});

describe("ChunkSupplier Retry-After", () => {
  it("waits as long as the server asks while audio is still loaded ahead", async () => {
    const h = harness({
      options: { backoffSec: [1] },
      table: tableOf(segOf(1, 10)),
    });
    h.state.p.frame = 5 * CH;
    h.need(1, 1);
    await h.flush();
    await h.fail(10, new ApiError("busy", "rate_limited", 429, null, null, 20));
    expect(h.timers).toEqual([20_000]);
  });
});

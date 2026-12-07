import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { keeperMetaBytes, seedPendingKeeper } from "../../test/keepers";
import { keeperMetaPath, MemorySink } from "../keeper/store";
import type { LocalTake } from "./recovery";
import * as recovery from "./recovery";
import {
  acksRecheckKey,
  localSegmentTotal,
  SCAN_TIMEOUT_MS,
  useLocalKeeper,
} from "./useLocalKeeper";

const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_g" };

function renderKeeper(sink: MemorySink | null, recheck = 0) {
  return renderHook(
    ({ recheck: key, sink: current }) =>
      useLocalKeeper({ sink: current, ...ids, settled: true, recheck: key }),
    { initialProps: { sink, recheck } },
  );
}

const read = (takes: [number, LocalTake][]) => ({
  kind: "read" as const,
  found: takes.some(([, take]) => take.unsent),
  settled: true,
  takes: new Map(takes),
});

type Who = { sessionId: string; participantId: string; takeIndex: number };

function renderWho(sink: MemorySink, who: Who) {
  return renderHook(
    ({ recheck, who: current }) =>
      useLocalKeeper({ sink, ...current, settled: true, recheck }),
    { initialProps: { recheck: 0, who } },
  );
}

async function settle(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("useLocalKeeper", () => {
  it("reads nothing while pending or without a sink", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    expect(renderKeeper(sink).result.current).toEqual({ kind: "unknown" });
    expect(renderKeeper(null).result.current).toEqual({ kind: "unknown" });
  });

  it("finds a WAV that is still on the device, as after a reload", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    const { result } = renderKeeper(sink);
    await waitFor(() =>
      expect(result.current).toEqual(
        read([
          [
            0,
            {
              segments: 1,
              spans: [{ startMs: 0, durationMs: 0.041666666666666664 }],
              unsent: true,
            },
          ],
        ]),
      ),
    );
  });

  it("counts the segments with audio the device holds, per take", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    const { result, rerender } = renderKeeper(sink);
    await waitFor(() => expect(localSegmentTotal(result.current)).toBe(1));
    await seedPendingKeeper(sink, { ...ids, segmentIndex: 1 });
    rerender({ sink, recheck: 1 });
    await waitFor(() => expect(localSegmentTotal(result.current)).toBe(2));
  });

  it("reads a device with nothing kept as holding no take", async () => {
    const { result } = renderKeeper(new MemorySink());
    await waitFor(() => expect(result.current).toEqual(read([])));
  });

  it("marks a read as taken before capture settled when it began unsettled", async () => {
    const sink = new MemorySink();
    const { result } = renderHook(() =>
      useLocalKeeper({
        sink,
        ...ids,
        settled: false,
        recheck: 0,
      }),
    );
    await waitFor(() =>
      expect(result.current).toMatchObject({ kind: "read", settled: false }),
    );
  });

  it("keeps a reclaimed segment with a complete marker counted, with no WAV left", async () => {
    const sink = new MemorySink();
    const wavPath = await seedPendingKeeper(sink, ids);
    await sink.write(keeperMetaPath(wavPath), keeperMetaBytes(ids));
    await sink.remove(wavPath);
    const { result } = renderKeeper(sink);
    await waitFor(() =>
      expect(result.current).toEqual(
        read([
          [
            0,
            {
              segments: 1,
              spans: [{ startMs: 0, durationMs: 0.08333333333333333 }],
              unsent: false,
            },
          ],
        ]),
      ),
    );
  });

  it("drops the take once its segment is gone and rechecked", async () => {
    const sink = new MemorySink();
    const wavPath = await seedPendingKeeper(sink, ids);
    const { result, rerender } = renderKeeper(sink);
    await waitFor(() => expect(result.current).toMatchObject({ found: true }));
    await sink.remove(wavPath);
    await sink.remove(keeperMetaPath(wavPath));
    rerender({ sink, recheck: 1 });
    await waitFor(() => expect(result.current).toEqual(read([])));
  });

  it("reports unknown while the scan is pending, and when it throws", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    expect(renderKeeper(sink).result.current).toEqual({ kind: "unknown" });
    vi.spyOn(recovery, "scanLocalTakes").mockRejectedValue(new Error("io"));
    const { result } = renderKeeper(sink);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(result.current).toEqual({ kind: "unknown" });
    vi.restoreAllMocks();
  });

  it("scans again after a short delay when a scan threw, once per recheck", async () => {
    vi.useFakeTimers();
    const scan = vi
      .spyOn(recovery, "scanLocalTakes")
      .mockRejectedValueOnce(new Error("io"))
      .mockResolvedValue(
        new Map([[0, { segments: 2, spans: [], unsent: true }]]),
      );
    const { result, rerender } = renderKeeper(new MemorySink());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current).toEqual({ kind: "unknown" });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    expect(scan).toHaveBeenCalledTimes(2);
    expect(result.current).toEqual(
      read([[0, { segments: 2, spans: [], unsent: true }]]),
    );
    scan.mockRejectedValue(new Error("io"));
    rerender({ sink: new MemorySink(), recheck: 1 });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(scan).toHaveBeenCalledTimes(4);
    expect(result.current).toEqual({ kind: "unreadable" });
  });

  it("gives up on a scan that never settles, then reads the device as unreadable after the retry", async () => {
    vi.useFakeTimers();
    const scan = vi
      .spyOn(recovery, "scanLocalTakes")
      .mockReturnValue(new Promise(() => undefined));
    const { result } = renderKeeper(new MemorySink());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000 - 1);
    });
    expect(scan).toHaveBeenCalledTimes(1);
    expect(result.current).toEqual({ kind: "unknown" });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(result.current).toEqual({ kind: "unknown" });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    expect(scan).toHaveBeenCalledTimes(2);
    expect(result.current).toEqual({ kind: "unknown" });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(result.current).toEqual({ kind: "unreadable" });
  });

  it("keeps a scan that settles inside the limit", async () => {
    vi.useFakeTimers();
    vi.spyOn(recovery, "scanLocalTakes").mockImplementation(
      () =>
        new Promise((resolve) =>
          setTimeout(
            () =>
              resolve(new Map([[0, { segments: 3, spans: [], unsent: true }]])),
            SCAN_TIMEOUT_MS - 100,
          ),
        ),
    );
    const { result } = renderKeeper(new MemorySink());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SCAN_TIMEOUT_MS);
    });
    expect(result.current).toEqual(
      read([[0, { segments: 3, spans: [], unsent: true }]]),
    );
  });

  it("keeps an unreadable device unreadable through the next recheck instead of reading it as unknown again", async () => {
    vi.useFakeTimers();
    const scan = vi
      .spyOn(recovery, "scanLocalTakes")
      .mockRejectedValue(new Error("io"));
    const sink = new MemorySink();
    const { result, rerender } = renderKeeper(sink);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    expect(result.current).toEqual({ kind: "unreadable" });
    const before = scan.mock.calls.length;
    rerender({ sink, recheck: 1 });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(scan.mock.calls.length).toBeGreaterThan(before);
    expect(result.current).toEqual({ kind: "unreadable" });
    scan.mockResolvedValue(
      new Map([[0, { segments: 1, spans: [], unsent: true }]]),
    );
    rerender({ sink, recheck: 2 });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(result.current).toEqual(
      read([[0, { segments: 1, spans: [], unsent: true }]]),
    );
  });
  it("pins the scan timeout to 5 seconds", () => {
    expect(SCAN_TIMEOUT_MS).toBe(5000);
  });

  it("forgets the unreadable verdict after a scan succeeds", async () => {
    vi.useFakeTimers();
    const scan = vi
      .spyOn(recovery, "scanLocalTakes")
      .mockRejectedValue(new Error("io"));
    const sink = new MemorySink();
    const { result, rerender } = renderKeeper(sink);
    await settle(2100);
    expect(result.current).toEqual({ kind: "unreadable" });
    scan.mockResolvedValue(
      new Map([[0, { segments: 1, spans: [], unsent: true }]]),
    );
    rerender({ sink, recheck: 1 });
    await settle(100);
    expect(result.current).toMatchObject({ kind: "read", found: true });
    scan.mockRejectedValue(new Error("io"));
    rerender({ sink, recheck: 2 });
    await settle(100);
    expect(result.current).toEqual({ kind: "unknown" });
    await settle(2100);
    expect(result.current).toEqual({ kind: "unreadable" });
  });

  it.each([
    ["session", { ...ids, sessionId: "room2" }],
    ["participant", { ...ids, participantId: "p_other" }],
    ["take", { ...ids, takeIndex: 1 }],
  ])(
    "does not carry an unreadable verdict over to another %s",
    async (_n, other) => {
      vi.useFakeTimers();
      vi.spyOn(recovery, "scanLocalTakes").mockRejectedValue(new Error("io"));
      const sink = new MemorySink();
      const { result, rerender } = renderWho(sink, ids);
      await settle(2100);
      expect(result.current).toEqual({ kind: "unreadable" });
      rerender({ recheck: 1, who: other });
      await settle(100);
      expect(result.current).toEqual({ kind: "unknown" });
      await settle(2100);
      expect(result.current).toEqual({ kind: "unreadable" });
    },
  );

  it("does not carry an unreadable verdict over to another sink", async () => {
    vi.useFakeTimers();
    vi.spyOn(recovery, "scanLocalTakes").mockRejectedValue(new Error("io"));
    const { result, rerender } = renderKeeper(new MemorySink());
    await settle(2100);
    expect(result.current).toEqual({ kind: "unreadable" });
    rerender({ sink: new MemorySink(), recheck: 1 });
    await settle(100);
    expect(result.current).toEqual({ kind: "unknown" });
    await settle(2100);
    expect(result.current).toEqual({ kind: "unreadable" });
  });

  it("does not carry a settled read of an earlier take over to the next take while its scan is pending", async () => {
    const sink = new MemorySink();
    const { result, rerender } = renderWho(sink, { ...ids });
    await waitFor(() => expect(result.current).toEqual(read([])));
    vi.spyOn(recovery, "scanLocalTakes").mockReturnValue(
      new Promise<never>(() => undefined),
    );
    rerender({ recheck: 1, who: { ...ids, takeIndex: 1 } });
    expect(result.current).toEqual({ kind: "unknown" });
  });

  it("does not carry a settled read over a capture that unsettled and settled again while the scan is pending", async () => {
    const sink = new MemorySink();
    const { result, rerender } = renderHook(
      ({ settled }) => useLocalKeeper({ sink, ...ids, settled, recheck: 0 }),
      { initialProps: { settled: true } },
    );
    await waitFor(() => expect(result.current).toEqual(read([])));
    vi.spyOn(recovery, "scanLocalTakes").mockReturnValue(
      new Promise<never>(() => undefined),
    );
    rerender({ settled: false });
    rerender({ settled: true });
    expect(result.current).toEqual({ kind: "unknown" });
  });
});

describe("acksRecheckKey", () => {
  it("changes when an acknowledged segment lands, so the scan sees its reclaimed WAV", () => {
    const acked = new Map([[0, { segments: 1, acked: true, landed: false }]]);
    const landed = new Map([[0, { segments: 1, acked: true, landed: true }]]);
    expect(acksRecheckKey(acked)).toBe("0.1.true.false");
    expect(acksRecheckKey(landed)).toBe("0.1.true.true");
  });
});

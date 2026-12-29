import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { hostRecordUploadTransport } from "../../api/sharesRecord";
import { deferred } from "../../test/deferred";
import {
  memoryUploadTransport,
  type RecordUploadStatus,
  type RecordUploadTransport,
} from "./transport";
import { useHostUploadPoll } from "./useRecordUpload";

const useHostUploadSegments = (
  transport: RecordUploadTransport | null,
  enabled: boolean,
) => useHostUploadPoll(transport, enabled).segments;

function status(participant: string): RecordUploadStatus {
  return {
    segments: [
      {
        participant_id: participant,
        take_index: 0,
        segment_index: 0,
        acked_parts: [0],
        file_ack: true,
      },
    ],
  };
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("polls every two seconds and retains the last successful rows on failure", async () => {
  const transport = memoryUploadTransport();
  const read = vi.spyOn(transport, "status").mockResolvedValue(status("first"));
  const { result } = renderHook(() => useHostUploadSegments(transport, true));
  await act(async () => {});
  expect(result.current).toEqual(status("first").segments);
  read.mockRejectedValueOnce(new Error("offline"));
  await act(async () => {
    vi.advanceTimersByTime(1999);
  });
  expect(read).toHaveBeenCalledTimes(1);
  await act(async () => {
    vi.advanceTimersByTime(1);
  });
  expect(read).toHaveBeenCalledTimes(2);
  expect(result.current).toEqual(status("first").segments);
  read.mockResolvedValue(status("next"));
  await act(async () => {
    vi.advanceTimersByTime(2000);
  });
  expect(result.current).toEqual(status("next").segments);
});

it("clears on disable, starts empty on re-enable and rejects the retired response", async () => {
  const transport = memoryUploadTransport();
  const old = deferred<RecordUploadStatus>();
  const fresh = deferred<RecordUploadStatus>();
  const read = vi
    .spyOn(transport, "status")
    .mockResolvedValueOnce(status("first"))
    .mockReturnValueOnce(old.promise)
    .mockReturnValueOnce(fresh.promise);
  const { result, rerender } = renderHook(
    ({ enabled }) => useHostUploadSegments(transport, enabled),
    { initialProps: { enabled: true } },
  );
  await act(async () => {});
  expect(result.current).toEqual(status("first").segments);
  await act(async () => {
    vi.advanceTimersByTime(2000);
  });
  expect(read).toHaveBeenCalledTimes(2);
  rerender({ enabled: false });
  expect(result.current).toEqual([]);
  // Only the unanswered read's own time limit is left; the interval is gone.
  expect(vi.getTimerCount()).toBe(1);
  rerender({ enabled: true });
  expect(read).toHaveBeenCalledTimes(3);
  expect(result.current).toEqual([]);
  await act(async () => {
    old.resolve(status("retired"));
  });
  expect(result.current).toEqual([]);
  await act(async () => {
    fresh.resolve(status("fresh"));
  });
  expect(result.current).toEqual(status("fresh").segments);
});

it("retains prior rows during an active transport change but rejects its old pending result", async () => {
  const a = memoryUploadTransport();
  const b = memoryUploadTransport();
  const old = deferred<RecordUploadStatus>();
  const fresh = deferred<RecordUploadStatus>();
  vi.spyOn(a, "status")
    .mockResolvedValueOnce(status("a"))
    .mockReturnValueOnce(old.promise);
  vi.spyOn(b, "status").mockReturnValue(fresh.promise);
  const { result, rerender } = renderHook(
    ({ transport }) => useHostUploadSegments(transport, true),
    { initialProps: { transport: a as RecordUploadTransport } },
  );
  await act(async () => {});
  await act(async () => {
    vi.advanceTimersByTime(2000);
  });
  rerender({ transport: b });
  expect(result.current).toEqual(status("a").segments);
  await act(async () => {
    old.resolve(status("retired-a"));
  });
  expect(result.current).toEqual(status("a").segments);
  await act(async () => {
    fresh.resolve(status("b"));
  });
  expect(result.current).toEqual(status("b").segments);
});

it("clears for a missing transport and releases its polling interval on unmount", async () => {
  const transport = memoryUploadTransport();
  const pending = deferred<RecordUploadStatus>();
  const read = vi
    .spyOn(transport, "status")
    .mockResolvedValueOnce(status("first"))
    .mockReturnValue(pending.promise);
  const { result, rerender, unmount } = renderHook<
    RecordUploadStatus["segments"],
    { current: RecordUploadTransport | null }
  >(
    ({ current }: { current: RecordUploadTransport | null }) =>
      useHostUploadSegments(current, true),
    { initialProps: { current: transport } },
  );
  await act(async () => {});
  expect(result.current).toEqual(status("first").segments);
  rerender({ current: null });
  expect(result.current).toEqual([]);
  expect(vi.getTimerCount()).toBe(0);
  rerender({ current: transport });
  expect(result.current).toEqual([]);
  unmount();
  expect(vi.getTimerCount()).toBe(1);
  await act(async () => {
    pending.resolve(status("retired"));
    vi.advanceTimersByTime(6000);
  });
  expect(read).toHaveBeenCalledTimes(2);
});

it("numbers its polls so a caller can tell rows that postdate an event", async () => {
  const transport = memoryUploadTransport();
  const first = deferred<RecordUploadStatus>();
  const second = deferred<RecordUploadStatus>();
  vi.spyOn(transport, "status")
    .mockReturnValueOnce(first.promise)
    .mockReturnValueOnce(second.promise);
  const { result } = renderHook(() => useHostUploadPoll(transport, true));
  expect(result.current.answeredSeq).toBe(0);
  let asked = 0;
  act(() => {
    asked = result.current.refresh() ?? 0;
  });
  expect(asked).toBe(2);
  // The newer poll answers first; the older one's late answer must not replace it.
  await act(async () => second.resolve(status("newer")));
  expect(result.current.answeredSeq).toBe(2);
  expect(result.current.segments).toEqual(status("newer").segments);
  await act(async () => first.resolve(status("older")));
  expect(result.current.answeredSeq).toBe(2);
  expect(result.current.segments).toEqual(status("newer").segments);
});

it("asks for no number when no poll can run, so the caller cannot wait on one", async () => {
  const { result } = renderHook(() => useHostUploadPoll(null, true));
  expect(result.current.refresh()).toBeNull();
});

/** A status read the host never answers: it ends only when its signal aborts it, as `fetch` does. */
function unanswered(signal?: AbortSignal): Promise<RecordUploadStatus> {
  return new Promise((_, reject) => {
    signal?.addEventListener("abort", () => reject(signal.reason));
  });
}

it("does not stack polls on a host that has not answered the last one", async () => {
  const transport = memoryUploadTransport();
  const read = vi.spyOn(transport, "status").mockImplementation(unanswered);
  renderHook(() => useHostUploadPoll(transport, true));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(9_999);
  });
  expect(read).toHaveBeenCalledTimes(1);
});

it("gives up on a status read that hangs and keeps polling", async () => {
  const transport = memoryUploadTransport();
  const read = vi
    .spyOn(transport, "status")
    .mockImplementationOnce(unanswered)
    .mockResolvedValue(status("back"));
  const { result } = renderHook(() => useHostUploadSegments(transport, true));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(9_999);
  });
  expect(read).toHaveBeenCalledTimes(1);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(2_001);
  });
  expect(result.current).toEqual(status("back").segments);
});

it("reads the host's status past the HTTP cache, so identical reads do not queue", async () => {
  const fetched = vi.fn(async (_url: string, _init?: RequestInit) =>
    Response.json({ segments: [] }),
  );
  vi.stubGlobal("fetch", fetched);
  await hostRecordUploadTransport("/p").status();
  expect(fetched.mock.calls[0]?.[1]?.cache).toBe("no-store");
});

import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  evictVideoStorage,
  fetchActiveVideoQuickFps,
  fetchVideoStorage,
} from "../api";
import { deferred } from "../test/deferred";
import {
  videoEvictionResult,
  videoStorageStatus,
} from "../test/videoStorageFixtures";
import { ApiError } from "../utils/apiError";
import { useVideoStorage } from "./useVideoStorage";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoStorage: vi.fn(),
  fetchActiveVideoQuickFps: vi.fn(),
  evictVideoStorage: vi.fn(),
}));

const PROJECT_A = "/Users/ada/Episodes/ep-12/episode.sharecut";
const PROJECT_B = "/Users/ada/Episodes/ep-13/episode.sharecut";

beforeEach(() => {
  vi.resetAllMocks();
});

describe("useVideoStorage", () => {
  it("issues zero requests when disabled or path is blank", async () => {
    const { result } = renderHook(() => useVideoStorage(false, PROJECT_A));
    const blank = renderHook(() => useVideoStorage(true, "   "));
    await Promise.resolve();

    expect(result.current.status).toBeNull();
    expect(blank.result.current.status).toBeNull();
    expect(result.current.activeQuickFps).toEqual([]);
    expect(result.current.busy).toBe(false);
    expect(result.current.error).toBeNull();
    expect(fetchVideoStorage).not.toHaveBeenCalled();
    expect(fetchActiveVideoQuickFps).not.toHaveBeenCalled();
    expect(evictVideoStorage).not.toHaveBeenCalled();

    await act(async () => {
      await result.current.refresh();
      await result.current.reclaim();
      await blank.result.current.refresh();
      await blank.result.current.reclaim();
    });
    expect(fetchVideoStorage).not.toHaveBeenCalled();
    expect(evictVideoStorage).not.toHaveBeenCalled();
  });

  it("skips camera lookup when storage is not visible", async () => {
    vi.mocked(fetchVideoStorage).mockResolvedValue({ visible: false });

    const { result } = renderHook(() => useVideoStorage(true, PROJECT_A));
    await waitFor(() => expect(result.current.status?.visible).toBe(false));

    expect(fetchVideoStorage).toHaveBeenCalledTimes(1);
    expect(fetchVideoStorage).toHaveBeenCalledWith(
      PROJECT_A,
      expect.any(AbortSignal),
      true,
    );
    expect(fetchActiveVideoQuickFps).not.toHaveBeenCalled();
    expect(result.current.activeQuickFps).toEqual([]);
    expect(result.current.error).toBeNull();
  });

  it("loads storage status and active camera quick_fps when visible", async () => {
    const status = videoStorageStatus();
    vi.mocked(fetchVideoStorage).mockResolvedValue(status);
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["fp-1", "fp-2"]);

    const { result } = renderHook(() => useVideoStorage(true, PROJECT_A));
    await waitFor(() =>
      expect(result.current.activeQuickFps).toEqual(["fp-1", "fp-2"]),
    );

    expect(result.current.status).toEqual(status);
    expect(result.current.error).toBeNull();
  });

  it("re-fetches fresh cameras on reclaim (picking up new imports) with targetBytes=0", async () => {
    const initial = videoStorageStatus();
    const after = videoStorageStatus({
      total_used_bytes: 512 * 1024 * 1024,
      reclaimable_bytes: 0,
    });
    const eviction = videoEvictionResult();

    vi.mocked(fetchVideoStorage)
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(after);
    vi.mocked(fetchActiveVideoQuickFps)
      .mockResolvedValueOnce(["fp-initial"])
      .mockResolvedValueOnce(["fp-initial", "fp-added-after-mount"]);
    vi.mocked(evictVideoStorage).mockResolvedValue(eviction);

    const { result } = renderHook(() => useVideoStorage(true, PROJECT_A));
    await waitFor(() =>
      expect(result.current.activeQuickFps).toEqual(["fp-initial"]),
    );

    await act(async () => {
      await result.current.reclaim();
    });

    expect(fetchActiveVideoQuickFps).toHaveBeenCalledTimes(2);
    expect(evictVideoStorage).toHaveBeenCalledWith({
      projectPath: PROJECT_A,
      targetBytes: 0,
      activeQuickFps: ["fp-initial", "fp-added-after-mount"],
      keepFullHd: true,
    });
    expect(result.current.lastEviction).toEqual(eviction);
    expect(result.current.status).toEqual(after);
    expect(result.current.activeQuickFps).toEqual([
      "fp-initial",
      "fp-added-after-mount",
    ]);
  });

  it("fails closed on reclaim when camera lookup rejects so active proxies are never wiped", async () => {
    const initial = videoStorageStatus();
    vi.mocked(fetchVideoStorage).mockResolvedValue(initial);
    vi.mocked(fetchActiveVideoQuickFps)
      .mockRejectedValueOnce(new Error("transient camera failure"))
      .mockRejectedValueOnce(new Error("Couldn't verify active cameras."));

    const { result } = renderHook(() => useVideoStorage(true, PROJECT_A));
    await waitFor(() => expect(result.current.status).toEqual(initial));
    await waitFor(() => expect(fetchActiveVideoQuickFps).toHaveBeenCalled());
    expect(result.current.error).toBeNull();

    await act(async () => {
      await result.current.reclaim();
    });

    expect(evictVideoStorage).not.toHaveBeenCalled();
    expect(result.current.error).toBe("Couldn't verify active cameras.");
    expect(result.current.status).toEqual(initial);
  });

  it("ignores stale out-of-order responses from earlier loads", async () => {
    const firstLoad = deferred<ReturnType<typeof videoStorageStatus>>();
    const secondLoad = deferred<ReturnType<typeof videoStorageStatus>>();
    const newer = videoStorageStatus({ total_used_bytes: 100 });
    const older = videoStorageStatus({ total_used_bytes: 999999 });

    vi.mocked(fetchVideoStorage)
      .mockReturnValueOnce(firstLoad.promise)
      .mockReturnValueOnce(secondLoad.promise);
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["fp-new"]);

    const { result } = renderHook(() => useVideoStorage(true, PROJECT_A));
    await waitFor(() => expect(fetchVideoStorage).toHaveBeenCalledTimes(1));

    let refreshDone: Promise<void> | undefined;
    act(() => {
      refreshDone = result.current.refresh();
    });
    await waitFor(() => expect(fetchVideoStorage).toHaveBeenCalledTimes(2));

    await act(async () => {
      secondLoad.resolve(newer);
      await refreshDone;
    });
    expect(result.current.status).toEqual(newer);

    await act(async () => {
      firstLoad.resolve(older);
      await Promise.resolve();
    });
    expect(result.current.status).toEqual(newer);
  });

  it("resets stale state and reloads when projectPath changes", async () => {
    const statusA = videoStorageStatus({ total_used_bytes: 111 });
    const statusB = videoStorageStatus({ total_used_bytes: 222 });
    const pendingB = deferred<ReturnType<typeof videoStorageStatus>>();
    vi.mocked(fetchVideoStorage)
      .mockResolvedValueOnce(statusA)
      .mockReturnValueOnce(pendingB.promise);
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["fp-a"]);

    const { result, rerender } = renderHook(
      ({ path }: { path: string }) => useVideoStorage(true, path),
      { initialProps: { path: PROJECT_A } },
    );
    await waitFor(() => expect(result.current.status).toEqual(statusA));

    rerender({ path: PROJECT_B });
    expect(result.current.status).toBeNull();
    expect(result.current.activeQuickFps).toEqual([]);

    await act(async () => {
      pendingB.resolve(statusB);
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.status).toEqual(statusB));
    expect(fetchVideoStorage).toHaveBeenLastCalledWith(
      PROJECT_B,
      expect.any(AbortSignal),
      true,
    );
  });

  it("guards concurrent reclaim calls and refreshes status after eviction", async () => {
    const initial = videoStorageStatus();
    const after = videoStorageStatus({
      total_used_bytes: 548 * 1024 * 1024,
      reclaimable_bytes: 0,
    });
    const pendingEvict = deferred<ReturnType<typeof videoEvictionResult>>();
    const eviction = videoEvictionResult();

    vi.mocked(fetchVideoStorage)
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(after);
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["fp-pinned"]);
    vi.mocked(evictVideoStorage).mockReturnValueOnce(pendingEvict.promise);

    const { result } = renderHook(() => useVideoStorage(true, PROJECT_A));
    await waitFor(() =>
      expect(result.current.activeQuickFps).toEqual(["fp-pinned"]),
    );

    let first: Promise<void> | undefined;
    let second: Promise<void> | undefined;
    act(() => {
      first = result.current.reclaim();
      second = result.current.reclaim();
    });

    await waitFor(() => expect(evictVideoStorage).toHaveBeenCalledTimes(1));
    expect(result.current.busy).toBe(true);
    expect(evictVideoStorage).toHaveBeenCalledWith({
      projectPath: PROJECT_A,
      targetBytes: 0,
      activeQuickFps: ["fp-pinned"],
      keepFullHd: true,
    });

    await act(async () => {
      pendingEvict.resolve(eviction);
      await Promise.all([first, second]);
    });

    expect(result.current.busy).toBe(false);
    expect(result.current.lastEviction).toEqual(eviction);
    expect(result.current.status).toEqual(after);
    expect(result.current.error).toBeNull();
  });

  it("surfaces eviction errors and keeps the previous status", async () => {
    const initial = videoStorageStatus();
    vi.mocked(fetchVideoStorage).mockResolvedValue(initial);
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["fp-pinned"]);
    vi.mocked(evictVideoStorage).mockRejectedValue(
      new ApiError("Cache folder is busy.", "project_busy", 409),
    );

    const { result } = renderHook(() => useVideoStorage(true, PROJECT_A));
    await waitFor(() =>
      expect(result.current.activeQuickFps).toEqual(["fp-pinned"]),
    );

    await act(async () => {
      await result.current.reclaim();
    });

    expect(result.current.error).toBe("Cache folder is busy.");
    expect(result.current.status).toEqual(initial);
    expect(result.current.busy).toBe(false);
  });

  it("ignores abort errors on unmount without surfacing an error", async () => {
    const pending = deferred<ReturnType<typeof videoStorageStatus>>();
    vi.mocked(fetchVideoStorage).mockReturnValueOnce(pending.promise);

    const { unmount } = renderHook(() => useVideoStorage(true, PROJECT_A));
    await waitFor(() => expect(fetchVideoStorage).toHaveBeenCalledTimes(1));

    const signal = vi.mocked(fetchVideoStorage).mock.calls[0]?.[1];
    expect(signal?.aborted).toBe(false);
    unmount();
    expect(signal?.aborted).toBe(true);

    pending.reject(new DOMException("Aborted", "AbortError"));
    await Promise.resolve();
  });

  it("fences loading by request ID across superseded refreshes, project switches, and reclaim", async () => {
    const initial = videoStorageStatus({ total_used_bytes: 100 });
    const ref1 = deferred<ReturnType<typeof videoStorageStatus>>();
    const ref2 = deferred<ReturnType<typeof videoStorageStatus>>();
    const ref3 = deferred<ReturnType<typeof videoStorageStatus>>();
    const evictDeferred = deferred<ReturnType<typeof videoEvictionResult>>();
    const afterEvict = videoStorageStatus({
      total_used_bytes: 50,
      reclaimable_bytes: 0,
    });

    vi.mocked(fetchVideoStorage)
      .mockResolvedValueOnce(initial)
      .mockReturnValueOnce(ref1.promise)
      .mockReturnValueOnce(ref2.promise)
      .mockReturnValueOnce(ref3.promise)
      .mockResolvedValueOnce(afterEvict);
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["fp-1"]);
    vi.mocked(evictVideoStorage).mockReturnValueOnce(evictDeferred.promise);

    const { result, rerender } = renderHook(
      ({ path }: { path: string }) => useVideoStorage(true, path),
      { initialProps: { path: PROJECT_A } },
    );
    await waitFor(() => expect(result.current.status).toEqual(initial));
    expect(result.current.loading).toBe(false);

    let p1!: Promise<void>;
    let p2!: Promise<void>;
    act(() => {
      p1 = result.current.refresh();
    });
    expect(result.current.loading).toBe(true);

    act(() => {
      p2 = result.current.refresh();
    });
    expect(result.current.loading).toBe(true);

    await act(async () => {
      ref1.reject(new DOMException("Aborted", "AbortError"));
      await p1;
    });
    // Superseded refresh #1 must not clear active loading for #2.
    expect(result.current.loading).toBe(true);

    const ref2Status = videoStorageStatus({ total_used_bytes: 200 });
    await act(async () => {
      ref2.resolve(ref2Status);
      await p2;
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.status).toEqual(ref2Status);

    // If reclaim() supersedes an in-flight refresh, loading clears cleanly.
    let p3!: Promise<void>;
    let pEvict!: Promise<void>;
    act(() => {
      p3 = result.current.refresh();
    });
    expect(result.current.loading).toBe(true);
    act(() => {
      pEvict = result.current.reclaim();
    });
    await waitFor(() => expect(evictVideoStorage).toHaveBeenCalledTimes(1));
    await act(async () => {
      evictDeferred.resolve(videoEvictionResult());
      ref3.reject(new DOMException("Aborted", "AbortError"));
      await Promise.all([p3, pEvict]);
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.status).toEqual(afterEvict);

    // Project switch clears loading scope immediately.
    vi.mocked(fetchVideoStorage).mockReturnValueOnce(
      deferred<ReturnType<typeof videoStorageStatus>>().promise,
    );
    act(() => {
      void result.current.refresh();
    });
    expect(result.current.loading).toBe(true);
    rerender({ path: PROJECT_B });
    expect(result.current.loading).toBe(false);
  });
});

import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchVideoManifest, type VideoManifestResponse } from "../api";
import { videoManifest } from "../test/videoMonitorFixtures";
import { useVideoReframePreview } from "./useVideoReframePreview";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    fetchVideoManifest: vi.fn(),
  };
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe("useVideoReframePreview", () => {
  it("fires zero network calls when disabled, guest/record-scoped, or quickFp is empty", () => {
    const disabled = renderHook(() =>
      useVideoReframePreview({
        enabled: false,
        projectPath: "/ep-1.sharecut",
        quickFp: "fp-a",
      }),
    );
    expect(disabled.result.current).toBeNull();

    const emptyFp = renderHook(() =>
      useVideoReframePreview({
        enabled: true,
        projectPath: "/ep-1.sharecut",
        quickFp: "  ",
      }),
    );
    expect(emptyFp.result.current).toBeNull();

    const guest = renderHook(() =>
      useVideoReframePreview({
        enabled: true,
        projectPath: "share:tok-1",
        quickFp: "fp-a",
      }),
    );
    expect(guest.result.current).toBeNull();

    const recordScoped = renderHook(() =>
      useVideoReframePreview({
        enabled: true,
        projectPath: "record:rec-1",
        quickFp: "fp-a",
      }),
    );
    expect(recordScoped.result.current).toBeNull();
    expect(fetchVideoManifest).not.toHaveBeenCalled();
  });

  it("loads manifest when enabled with quickFp and fails closed silently on errors", async () => {
    const expected = videoManifest({ quick_fp: "fp-a" });
    vi.mocked(fetchVideoManifest).mockResolvedValueOnce(expected);

    const { result, rerender } = renderHook(
      ({ quickFp }: { readonly quickFp: string | null }) =>
        useVideoReframePreview({
          enabled: true,
          projectPath: "/ep-live.sharecut",
          quickFp,
        }),
      { initialProps: { quickFp: "fp-a" as string | null } },
    );

    await waitFor(() => expect(result.current).toEqual(expected));
    expect(fetchVideoManifest).toHaveBeenCalledWith(
      "/ep-live.sharecut",
      "fp-a",
      expect.any(AbortSignal),
    );

    vi.mocked(fetchVideoManifest).mockRejectedValueOnce(
      new Error("404 missing"),
    );
    rerender({ quickFp: "fp-missing" });
    expect(result.current).toBeNull();
    await waitFor(() => expect(fetchVideoManifest).toHaveBeenCalledTimes(2));
    expect(result.current).toBeNull();
  });

  it("aborts in-flight fetch on camera or project switch and drops stale responses", async () => {
    const first = deferred<VideoManifestResponse>();
    const signals: AbortSignal[] = [];
    vi.mocked(fetchVideoManifest).mockImplementation((_path, fp, signal) => {
      if (signal) signals.push(signal);
      if (fp === "fp-a") return first.promise;
      return Promise.resolve(videoManifest({ quick_fp: fp }));
    });

    const { result, rerender } = renderHook(
      ({ quickFp }: { readonly quickFp: string | null }) =>
        useVideoReframePreview({
          enabled: true,
          projectPath: "/ep-switch.sharecut",
          quickFp,
        }),
      { initialProps: { quickFp: "fp-a" as string | null } },
    );

    expect(signals[0]?.aborted).toBe(false);
    rerender({ quickFp: "fp-b" });
    expect(signals[0]?.aborted).toBe(true);

    first.resolve(videoManifest({ quick_fp: "fp-a" }));
    await waitFor(() => expect(result.current?.quick_fp).toBe("fp-b"));
  });
});

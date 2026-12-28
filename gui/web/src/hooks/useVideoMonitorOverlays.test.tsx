import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchVideoOverlays, type OverlayListResponse } from "../api";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import type { HistoryEntryId } from "../types/project";
import { EMPTY_MONITOR_OVERLAY_BUNDLE } from "../video/monitorOverlays";
import { useVideoMonitorOverlays } from "./useVideoMonitorOverlays";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    fetchVideoOverlays: vi.fn(),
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

describe("useVideoMonitorOverlays", () => {
  it("uses inline project overlays with zero network calls and stays silent when disabled or guest-scoped", () => {
    const projectWithInline = {
      tracks: [{ id: "trk-host", speaker: "Alex Rivera" }],
      program: {
        overlays: [
          {
            id: "ov-inline",
            kind: "lower_third",
            start: 1,
            end: 5,
            ref: "trk-host",
            z: 0,
          },
        ],
      },
    };

    const inlineHook = renderHook(() =>
      useVideoMonitorOverlays({
        enabled: true,
        projectPath: "/ep-inline.sharecut",
        project: projectWithInline,
      }),
    );
    expect(inlineHook.result.current.overlays).toHaveLength(1);
    expect(inlineHook.result.current.overlays[0]?.overlayId).toBe("ov-inline");
    expect(fetchVideoOverlays).not.toHaveBeenCalled();

    const disabled = renderHook(() =>
      useVideoMonitorOverlays({
        enabled: false,
        projectPath: "/ep-disabled.sharecut",
        project: null,
      }),
    );
    expect(disabled.result.current).toEqual(EMPTY_MONITOR_OVERLAY_BUNDLE);

    const guest = renderHook(() =>
      useVideoMonitorOverlays({
        enabled: true,
        projectPath: "share:tok-1",
        project: null,
      }),
    );
    expect(guest.result.current).toEqual(EMPTY_MONITOR_OVERLAY_BUNDLE);
    expect(fetchVideoOverlays).not.toHaveBeenCalled();
  });

  it("hydrates overlays from GET /api/video/overlays once per (projectPath, reloadEpoch) and fails closed silently", async () => {
    vi.mocked(fetchVideoOverlays).mockResolvedValueOnce({
      visible: true,
      overlays: [
        {
          id: "ov-live-1",
          kind: "lower_third",
          start_sec: 2,
          end_sec: 6,
          duration_sec: 4,
          ref: "trk-1",
          z: 0,
        },
        {
          id: "ov-live-2",
          kind: "broll",
          start_sec: 8,
          end_sec: 12,
          duration_sec: 4,
          ref: "src-broll",
          z: 1,
          media_path: "/Users/host/secret/skyline.mp4",
        },
      ],
    });

    const project = {
      tracks: [{ id: "trk-1", speaker: "Samira" }],
      sources: [
        {
          id: "src-broll",
          video: { width: 1080, height: 1920, rotation: 90 },
        },
      ],
    };

    const { result, rerender } = renderHook(
      ({ epoch }: { readonly epoch: number }) =>
        useVideoMonitorOverlays({
          enabled: true,
          projectPath: "/ep-live.sharecut",
          project,
          reloadEpoch: epoch,
        }),
      { initialProps: { epoch: 0 } },
    );

    await waitFor(() => expect(result.current.overlays).toHaveLength(2));
    expect(fetchVideoOverlays).toHaveBeenCalledTimes(1);
    expect(fetchVideoOverlays).toHaveBeenCalledWith({
      projectPath: "/ep-live.sharecut",
      signal: expect.any(AbortSignal),
    });

    const lt = result.current.overlays[0];
    expect(lt?.content.kind).toBe("lower_third");
    if (lt?.content.kind === "lower_third") {
      expect(lt.content.displayName).toBe("Samira");
    }
    expect(result.current.sourceDims["src-broll"]).toEqual([1920, 1080]);
    expect(result.current.mediaLabels["src-broll"]).toBe("skyline.mp4");

    // Re-rendering without changing (projectPath, reloadEpoch) issues zero extra fetches
    rerender({ epoch: 0 });
    expect(fetchVideoOverlays).toHaveBeenCalledTimes(1);

    // Bumping reloadEpoch triggers fresh fetch and silent fail-closed fallback on error
    vi.mocked(fetchVideoOverlays).mockRejectedValueOnce(
      new Error("404 no_video"),
    );
    rerender({ epoch: 1 });
    await waitFor(() => expect(fetchVideoOverlays).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(result.current).toEqual(EMPTY_MONITOR_OVERLAY_BUNDLE),
    );
  });

  it("reads them again after an edit and shows the old ones until then", async () => {
    const title = (id: string) => ({
      visible: true,
      overlays: [
        {
          id,
          kind: "lower_third" as const,
          start_sec: 2,
          end_sec: 6,
          duration_sec: 4,
          ref: "trk-1",
          z: 0,
        },
      ],
    });
    vi.mocked(fetchVideoOverlays).mockResolvedValueOnce(title("before"));
    useDawStore.setState({ project: minimalProject() });
    const { result } = renderHook(() =>
      useVideoMonitorOverlays({
        enabled: true,
        projectPath: "/ep-live.sharecut",
        project: null,
      }),
    );
    const shown = () => result.current.overlays.map((row) => row.overlayId);
    await waitFor(() => expect(shown()).toEqual(["before"]));

    vi.mocked(fetchVideoOverlays).mockResolvedValueOnce(title("after"));
    const project = minimalProject();
    const edit = (head: string) =>
      act(() =>
        useDawStore.setState({
          project: {
            ...project,
            history: {
              ...project.history,
              head_id: head as HistoryEntryId,
              edit_head_id: head as HistoryEntryId,
            },
          },
        }),
      );
    edit("h2");
    expect(shown()).toEqual(["before"]);
    await waitFor(() => expect(shown()).toEqual(["after"]));

    vi.mocked(fetchVideoOverlays).mockRejectedValueOnce(new Error("offline"));
    edit("h3");
    await waitFor(() => expect(fetchVideoOverlays).toHaveBeenCalledTimes(3));
    await act(async () => {});
    expect(shown()).toEqual(["after"]);
    act(() => useDawStore.setState({ project: null }));
  });

  it("aborts in-flight overlay requests and ignores stale responses on project switch", async () => {
    const first = deferred<OverlayListResponse>();
    const signals: AbortSignal[] = [];
    vi.mocked(fetchVideoOverlays).mockImplementation(
      ({ projectPath, signal }) => {
        if (signal) signals.push(signal);
        if (projectPath === "/ep-a") {
          return first.promise;
        }
        return Promise.resolve({ visible: false, overlays: [] });
      },
    );

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoMonitorOverlays({
          enabled: true,
          projectPath: path,
          project: { tracks: [] },
        }),
      { initialProps: { path: "/ep-a" } },
    );

    expect(signals[0]?.aborted).toBe(false);
    rerender({ path: "/ep-b" });
    expect(signals[0]?.aborted).toBe(true);

    first.resolve({
      visible: true,
      overlays: [
        {
          id: "stale-ov",
          kind: "lower_third",
          start_sec: 0,
          end_sec: 3,
          duration_sec: 3,
          ref: "spk-1",
          z: 0,
        },
      ],
    });
    await waitFor(() => expect(fetchVideoOverlays).toHaveBeenCalledTimes(2));
    expect(result.current).toEqual(EMPTY_MONITOR_OVERLAY_BUNDLE);
  });
});

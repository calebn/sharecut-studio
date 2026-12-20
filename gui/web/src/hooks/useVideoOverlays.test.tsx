import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  addVideoOverlay,
  fetchVideoOverlays,
  planVideoOverlayLayout,
  removeVideoOverlay,
} from "../api";
import {
  overlayEntry,
  overlayLayoutPlanResponse,
  overlayListResponse,
  overlayMutationResponse,
} from "../test/videoOverlaysFixtures";
import { useVideoOverlays } from "./useVideoOverlays";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoOverlays: vi.fn(),
  addVideoOverlay: vi.fn(),
  removeVideoOverlay: vi.fn(),
  planVideoOverlayLayout: vi.fn(),
}));

const PROJECT_A = "/episodes/ep-a/episode.sharecut";
const PROJECT_B = "/episodes/ep-b/episode.sharecut";

describe("useVideoOverlays", () => {
  beforeEach(() => {
    vi.mocked(fetchVideoOverlays).mockResolvedValue(overlayListResponse());
  });

  afterEach(() => {
    vi.resetAllMocks();
  });

  it("does not fetch when disabled or without a project path", () => {
    const { result: disabled } = renderHook(() =>
      useVideoOverlays({ enabled: false, projectPath: PROJECT_A }),
    );
    expect(disabled.current.visible).toBe(false);
    expect(disabled.current.loading).toBe(false);

    const { result: home } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: "" }),
    );
    expect(home.current.visible).toBe(false);
    expect(fetchVideoOverlays).not.toHaveBeenCalled();
  });

  it("respects strict visible === false sovereignty on audio-only projects", async () => {
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ visible: false, overlays: [] }),
    );

    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );

    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });
    expect(result.current.visible).toBe(false);
    expect(result.current.overlays).toEqual([]);
  });

  it("loads overlays, sorts deterministically, and executes add/remove/layout preview", async () => {
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({
        overlays: [
          overlayEntry({ id: "ov-late", z: 1, start_sec: 5, end_sec: 9 }),
          overlayEntry({ id: "ov-early", z: 0, start_sec: 1, end_sec: 4 }),
        ],
      }),
    );
    vi.mocked(addVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "add",
        overlay_id: "ov-new",
        overlay: overlayEntry({
          id: "ov-new",
          kind: "broll",
          ref: "clip-broll",
          start_sec: 10,
          end_sec: 15,
          z: 0,
        }),
        overlays: [
          overlayEntry({ id: "ov-early", z: 0, start_sec: 1, end_sec: 4 }),
          overlayEntry({
            id: "ov-new",
            kind: "broll",
            ref: "clip-broll",
            start_sec: 10,
            end_sec: 15,
            z: 0,
          }),
          overlayEntry({ id: "ov-late", z: 1, start_sec: 5, end_sec: 9 }),
        ],
      }),
    );
    vi.mocked(removeVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "remove",
        overlay_id: "ov-early",
        overlay: null,
        overlays: [
          overlayEntry({ id: "ov-late", z: 1, start_sec: 5, end_sec: 9 }),
        ],
      }),
    );
    vi.mocked(planVideoOverlayLayout).mockResolvedValue(
      overlayLayoutPlanResponse({ aspect: "9:16", width: 1080, height: 1920 }),
    );

    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    expect(result.current.loading).toBe(true);

    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });
    expect(result.current.overlays.map((ov) => ov.id)).toEqual([
      "ov-early",
      "ov-late",
    ]);

    act(() => {
      result.current.setKind("broll");
      result.current.setRef("clip-broll");
      result.current.setStartText("10");
      result.current.setEndText("15");
      result.current.setMediaPath("broll/desk.mp4");
    });
    await act(async () => {
      await result.current.addOverlay();
    });
    expect(addVideoOverlay).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        kind: "broll",
        ref: "clip-broll",
        startSec: 10,
        endSec: 15,
        mediaPath: "broll/desk.mp4",
      }),
    );
    expect(result.current.overlays.map((ov) => ov.id)).toEqual([
      "ov-early",
      "ov-new",
      "ov-late",
    ]);

    await act(async () => {
      await result.current.removeOverlay("ov-early");
    });
    expect(removeVideoOverlay).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        overlayId: "ov-early",
      }),
    );

    act(() => {
      result.current.setLayoutAspect("9:16");
      result.current.setLayoutTSecText("3");
    });
    await act(async () => {
      await result.current.previewLayout();
    });
    expect(result.current.lastLayout?.aspect).toBe("9:16");
  });

  it("blocks invalid end <= start bounds without hitting the API", async () => {
    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    act(() => {
      result.current.setStartText("8");
      result.current.setEndText("4");
    });
    expect(result.current.addValidationError).toBe(
      "Overlay end time must be after start time.",
    );

    await act(async () => {
      await result.current.addOverlay();
    });
    expect(addVideoOverlay).not.toHaveBeenCalled();
    expect(result.current.error).toBe(
      "Overlay end time must be after start time.",
    );

    act(() => {
      result.current.setEndText("12");
      result.current.setZText("-1");
    });
    expect(result.current.addValidationError).toBe(
      "Overlay row must be zero or greater.",
    );
  });

  it("isolates inflight mutation rejections and drafts across project switches", async () => {
    let rejectAdd!: (err: Error) => void;
    vi.mocked(addVideoOverlay).mockImplementation(
      () =>
        new Promise((_, reject) => {
          rejectAdd = reject;
        }),
    );

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoOverlays({ enabled: true, projectPath: path }),
      { initialProps: { path: PROJECT_A } },
    );
    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    act(() => {
      result.current.setKind("still");
    });
    let pendingPromise!: Promise<void>;
    act(() => {
      pendingPromise = result.current.addOverlay();
    });
    expect(result.current.busy).toBe(true);

    rerender({ path: PROJECT_B });
    expect(result.current.busy).toBe(false);
    expect(result.current.draft.kind).toBe("lower_third");

    await act(async () => {
      rejectAdd(new Error("Stale overlay error"));
      await pendingPromise;
    });
    expect(result.current.error).toBeNull();
  });
});

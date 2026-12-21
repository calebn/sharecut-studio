import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  addVideoOverlay,
  fetchVideoOverlays,
  planVideoOverlayLayout,
  removeVideoOverlay,
  updateVideoOverlay,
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
  updateVideoOverlay: vi.fn(),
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

  it("supports inline edit validation, PATCH save, cancel, remove cleanup, and path isolation", async () => {
    const initialA = overlayEntry({
      id: "ov-1",
      kind: "lower_third",
      ref: "speaker-1",
      start_sec: 2,
      end_sec: 6,
      z: 0,
    });
    const otherA = overlayEntry({
      id: "ov-2",
      kind: "broll",
      ref: "desk-broll",
      start_sec: 10,
      end_sec: 14,
      z: 1,
    });
    const updatedA = overlayEntry({
      id: "ov-1",
      kind: "lower_third",
      ref: "speaker-2",
      start_sec: 3,
      end_sec: 8,
      z: 2,
    });
    const overlayB = overlayEntry({
      id: "ov-b",
      kind: "still",
      ref: "card-b",
      start_sec: 1,
      end_sec: 4,
      z: 0,
    });

    vi.mocked(fetchVideoOverlays).mockImplementation(async ({ projectPath }) =>
      projectPath === PROJECT_A
        ? overlayListResponse({ overlays: [initialA, otherA] })
        : overlayListResponse({ overlays: [overlayB] }),
    );
    vi.mocked(updateVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "update",
        overlay_id: "ov-1",
        overlay: updatedA,
        overlays: [otherA, updatedA],
      }),
    );
    vi.mocked(removeVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "remove",
        overlay_id: "ov-2",
        overlay: null,
        overlays: [updatedA],
      }),
    );

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoOverlays({ enabled: true, projectPath: path }),
      { initialProps: { path: PROJECT_A } },
    );

    await waitFor(() => {
      expect(result.current.overlays).toHaveLength(2);
    });

    act(() => {
      result.current.startEditingOverlay("ov-1");
    });
    expect(result.current.editingOverlayId).toBe("ov-1");
    expect(result.current.editDraft).toEqual({
      startText: "2",
      endText: "6",
      zText: "0",
      ref: "speaker-1",
    });

    // Invalid bounds & bad z & control chars are blocked without calling PATCH
    act(() => {
      result.current.setEditStartText("7");
      result.current.setEditEndText("6");
    });
    expect(result.current.editValidationError).toBe(
      "Overlay end time must be after start time.",
    );
    await act(async () => {
      await result.current.saveOverlayEdit();
    });
    expect(updateVideoOverlay).not.toHaveBeenCalled();
    expect(result.current.error).toBe(
      "Overlay end time must be after start time.",
    );

    act(() => {
      result.current.setEditStartText("-1");
      result.current.setEditEndText("6");
    });
    expect(result.current.editValidationError).toBe(
      "Overlay start time must be zero or greater.",
    );

    act(() => {
      result.current.setEditStartText("3");
      result.current.setEditEndText("8");
      result.current.setEditZText("-1");
    });
    expect(result.current.editValidationError).toBe(
      "Overlay row must be zero or greater.",
    );

    act(() => {
      result.current.setEditZText("2");
      result.current.setEditRef("bad\nid");
    });
    expect(result.current.editValidationError).toBe(
      "Target ID cannot contain control characters.",
    );

    // Valid edit saves via PATCH and clears editing state
    act(() => {
      result.current.setEditRef("speaker-2");
    });
    expect(result.current.editValidationError).toBeNull();
    await act(async () => {
      await result.current.saveOverlayEdit();
    });
    expect(updateVideoOverlay).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        overlayId: "ov-1",
        startSec: 3,
        endSec: 8,
        z: 2,
        ref: "speaker-2",
        aspect: "16:9",
      }),
    );
    expect(result.current.editingOverlayId).toBeNull();
    expect(result.current.editDraft).toBeNull();
    expect(result.current.overlays.map((o) => o.ref)).toEqual([
      "desk-broll",
      "speaker-2",
    ]);

    // Cancel clears editing state
    act(() => {
      result.current.startEditingOverlay("ov-2");
    });
    expect(result.current.editingOverlayId).toBe("ov-2");
    act(() => {
      result.current.cancelEditingOverlay();
    });
    expect(result.current.editingOverlayId).toBeNull();
    expect(result.current.editDraft).toBeNull();

    // Removing the currently edited overlay clears edit state
    act(() => {
      result.current.startEditingOverlay("ov-2");
    });
    await act(async () => {
      await result.current.removeOverlay("ov-2");
    });
    expect(result.current.editingOverlayId).toBeNull();
    expect(result.current.editDraft).toBeNull();

    // Switching projects isolates edit state
    act(() => {
      result.current.startEditingOverlay("ov-1");
    });
    expect(result.current.editingOverlayId).toBe("ov-1");
    rerender({ path: PROJECT_B });
    await waitFor(() => {
      expect(result.current.overlays.map((o) => o.id)).toEqual(["ov-b"]);
    });
    expect(result.current.editingOverlayId).toBeNull();
    expect(result.current.editDraft).toBeNull();
  });

  it("uses moveToSec and omits unchanged ref on duration-preserving b-roll shifts", async () => {
    const broll = overlayEntry({
      id: "ov-broll",
      kind: "broll",
      ref: "desk-broll",
      start_sec: 10,
      end_sec: 14,
      z: 1,
    });
    const shifted = overlayEntry({
      ...broll,
      start_sec: 5,
      end_sec: 9,
      z: 0,
    });
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ overlays: [broll] }),
    );
    vi.mocked(updateVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "update",
        overlay_id: "ov-broll",
        overlay: shifted,
        overlays: [shifted],
      }),
    );

    const { result } = renderHook(() =>
      useVideoOverlays({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => {
      expect(result.current.overlays).toHaveLength(1);
    });

    act(() => {
      result.current.startEditingOverlay("ov-broll");
    });
    act(() => {
      result.current.setEditStartText("5");
      result.current.setEditEndText("9");
      result.current.setEditZText("0");
    });
    await act(async () => {
      await result.current.saveOverlayEdit();
    });

    const callArg = vi.mocked(updateVideoOverlay).mock.calls[0]?.[0];
    expect(callArg).toEqual(
      expect.objectContaining({
        projectPath: PROJECT_A,
        overlayId: "ov-broll",
        moveToSec: 5,
        z: 0,
      }),
    );
    expect(callArg?.startSec).toBeUndefined();
    expect(callArg?.endSec).toBeUndefined();
    expect(callArg?.ref).toBeUndefined();
  });

  it("enforces phoneSingleRow z=0 on add/edit, passes dropPhoneConflicts on preview, and handles desktop↔phone flips", async () => {
    const highRow = overlayEntry({
      id: "ov-high",
      kind: "lower_third",
      ref: "speaker-1",
      start_sec: 2,
      end_sec: 6,
      z: 2,
    });
    const flattened = overlayEntry({ ...highRow, z: 0 });
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ overlays: [highRow] }),
    );
    vi.mocked(addVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "add",
        overlay_id: "ov-added",
        overlay: flattened,
        overlays: [flattened, highRow],
      }),
    );
    vi.mocked(updateVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "update",
        overlay_id: "ov-high",
        overlay: flattened,
        overlays: [flattened],
      }),
    );
    vi.mocked(planVideoOverlayLayout).mockResolvedValue(
      overlayLayoutPlanResponse({ aspect: "9:16", width: 1080, height: 1920 }),
    );

    const { result, rerender } = renderHook(
      ({ isPhone }: { readonly isPhone: boolean }) =>
        useVideoOverlays({ enabled: true, projectPath: PROJECT_A, isPhone }),
      { initialProps: { isPhone: false } },
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.isPhone).toBe(false);

    // Desktop invalid z=-1 blocks add, then flipping to phone clears block & forces z=0.
    act(() => {
      result.current.setZText("-1");
    });
    expect(result.current.addValidationError).toBe(
      "Overlay row must be zero or greater.",
    );

    rerender({ isPhone: true });
    expect(result.current.isPhone).toBe(true);
    expect(result.current.addValidationError).toBeNull();

    await act(async () => {
      await result.current.addOverlay();
    });
    expect(addVideoOverlay).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        z: 0,
        phoneSingleRow: true,
      }),
    );

    // Editing a z>0 overlay on phone allows immediate save to z=0 with phoneSingleRow: true.
    act(() => {
      result.current.startEditingOverlay("ov-high");
    });
    expect(result.current.editValidationError).toBeNull();
    await act(async () => {
      await result.current.saveOverlayEdit();
    });
    expect(updateVideoOverlay).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        overlayId: "ov-high",
        z: 0,
        phoneSingleRow: true,
      }),
    );

    await act(async () => {
      await result.current.previewLayout();
    });
    expect(planVideoOverlayLayout).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        phoneSingleRow: true,
        dropPhoneConflicts: true,
      }),
    );

    // Flipping back to desktop restores desktop zText validation.
    rerender({ isPhone: false });
    expect(result.current.isPhone).toBe(false);
    expect(result.current.addValidationError).toBe(
      "Overlay row must be zero or greater.",
    );
  });
});

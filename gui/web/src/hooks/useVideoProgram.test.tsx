import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchVideoCameras, submitDocumentCommand } from "../api";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { DocumentCommand } from "../types/documentCommands.generated";
import { useVideoProgram } from "./useVideoProgram";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoCameras: vi.fn(),
  submitDocumentCommand: vi.fn().mockResolvedValue({ ok: true }),
}));

const PROJECT_PATH = "/episodes/ep-program/episode.sharecut";

function makeSyncedTwoCams() {
  return [
    videoCamera({
      camera_id: "cam-1",
      label: "Host camera",
      follows_track_id: "t-host",
      media: [videoCameraMedia({ synced: true })],
    }),
    videoCamera({
      camera_id: "cam-2",
      label: "Guest camera",
      follows_track_id: "t-guest",
      media: [
        videoCameraMedia({
          media_id: "media-b",
          quick_fp: "fp-cam-b",
          synced: true,
        }),
      ],
    }),
  ];
}

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
  vi.mocked(submitDocumentCommand).mockResolvedValue({ ok: true });
});

afterEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
});

describe("useVideoProgram", () => {
  it("stays inactive with zero network or storage reads when disabled, guest-scoped, or blank", () => {
    renderHook(() =>
      useVideoProgram({ enabled: false, projectPath: PROJECT_PATH }),
    );
    renderHook(() =>
      useVideoProgram({ enabled: true, projectPath: "share:tok-1" }),
    );
    renderHook(() => useVideoProgram({ enabled: true, projectPath: "   " }));

    expect(fetchVideoCameras).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
  });

  it("supports Direct the show onboarding, persisted dismiss via storage, live pins, and director review queue", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: makeSyncedTwoCams(),
    });

    const onSeek = vi.fn();
    let livePlayhead = 4;

    const { result, rerender } = renderHook(
      ({ isPlaying }: { readonly isPlaying: boolean }) =>
        useVideoProgram({
          enabled: true,
          projectPath: PROJECT_PATH,
          isPlaying,
          durationSec: 20,
          trackSpeakerById: { "t-host": "Host", "t-guest": "Guest" },
          getPlayheadSec: () => livePlayhead,
          onSeek,
        }),
      { initialProps: { isPlaying: false } },
    );

    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.directShowCard.visible).toBe(true);
    expect(result.current.angleStrip.items).toHaveLength(4); // 2 cameras + Wide + Grid

    act(() => {
      result.current.directTheShow();
    });
    expect(result.current.directShowCard.visible).toBe(false);
    expect(result.current.shots.length).toBeGreaterThan(0);
    expect(result.current.reviewQueue?.unreviewedCount).toBe(
      result.current.shots.length,
    );
    expect(result.current.inspector.whyHeading).toBe("Why this angle");

    // Step review queue & mark single shot reviewed
    act(() => {
      result.current.jumpNextUnreviewed();
    });
    expect(onSeek).toHaveBeenCalled();
    const reviewedTargetId = result.current.activeShot?.shotId ?? "";
    act(() => {
      result.current.markShotReviewed(reviewedTargetId);
    });
    expect(result.current.activeShot?.reviewed).toBe(true);

    // Live playing switch -> pin + End pin emits live_switch shot
    rerender({ isPlaying: true });
    livePlayhead = 8;
    act(() => {
      expect(
        result.current.handleSwitchKey({
          code: "Digit2",
          key: "2",
        }),
      ).toBe(true);
    });
    expect(result.current.hasActivePin).toBe(true);

    livePlayhead = 11;
    act(() => {
      expect(
        result.current.handleSwitchKey({
          code: "Escape",
          key: "Escape",
        }),
      ).toBe(true);
    });
    expect(result.current.hasActivePin).toBe(false);
    expect(result.current.activeShot?.origin).toBe("pinned");
    expect(result.current.activeShot?.reason).toBe("live_switch");

    // Text input ignores shortcuts
    expect(
      result.current.handleSwitchKey({
        code: "Digit1",
        isTextInputFocused: true,
      }),
    ).toBe(false);
  });

  it("persists Keep manual dismissal per episode via storage and surfaces waiting-for-sync on unsynced cameras", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-1",
          label: "Camera 1",
          media: [videoCameraMedia({ synced: true })],
        }),
        videoCamera({
          camera_id: "cam-2",
          label: "Camera 2",
          media: [videoCameraMedia({ media_id: "m2", synced: false })],
        }),
      ],
    });

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoProgram({ enabled: true, projectPath: path }),
      { initialProps: { path: PROJECT_PATH } },
    );

    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.directShowCard.hiddenReason).toBe("waiting_for_sync");
    expect(result.current.angleStrip.items[1]?.disabled).toBe(true);

    act(() => {
      result.current.dismissCard();
    });
    expect(localStorage.length).toBe(1);

    rerender({ path: "/episodes/other/episode.sharecut" });
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.directShowCard.hiddenReason).toBe("waiting_for_sync");
  });

  it("blocks unsynced keyboard pins/previews, survives backward seek during live pin, toggles pin cleanly, and handles ep-a -> ep-b -> ep-a aborts", async () => {
    let camBSynced = false;
    vi.mocked(fetchVideoCameras).mockImplementation(async () => ({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "",
          label: "Ignored empty id",
          media: [videoCameraMedia({ synced: true })],
        }),
        videoCamera({
          camera_id: "cam-1",
          label: "Host",
          follows_track_id: "t-host",
          media: [videoCameraMedia({ synced: camBSynced })],
        }),
        videoCamera({
          camera_id: "cam-1",
          label: "Duplicate",
          media: [videoCameraMedia({ synced: true })],
        }),
        videoCamera({
          camera_id: "cam-2",
          label: "Guest",
          follows_track_id: "t-guest",
          media: [videoCameraMedia({ media_id: "m2", synced: true })],
        }),
      ],
    }));

    let playhead = 8;
    const { result, rerender } = renderHook(
      ({
        path,
        playing,
      }: {
        readonly path: string;
        readonly playing: boolean;
      }) =>
        useVideoProgram({
          enabled: true,
          projectPath: path,
          isPlaying: playing,
          durationSec: 10,
          initialShots: [
            {
              shotId: "shot-pin-1",
              startSec: 0,
              endSec: 5,
              origin: "pinned",
              kind: "camera",
              cameraId: "cam-2",
              layout: "single",
              reason: "manual_pin",
              pinned: true,
              reviewed: false,
            },
            {
              shotId: "shot-auto-2",
              startSec: 5,
              endSec: 10,
              origin: "auto",
              kind: "camera",
              cameraId: "cam-2",
              layout: "single",
              reason: "active_speaker",
              pinned: false,
              reviewed: false,
            },
          ],
          getPlayheadSec: () => playhead,
        }),
      { initialProps: { path: PROJECT_PATH, playing: true } },
    );

    await waitFor(() => expect(result.current.visible).toBe(true));
    // Blank and duplicate camera_ids filtered; unsynced cam-1 blocks keyboard pin + preview
    expect(result.current.cameras).toHaveLength(2);
    let unsyncedHandled = false;
    act(() => {
      unsyncedHandled = result.current.handleSwitchKey({
        code: "Digit1",
        key: "1",
      });
    });
    expect(unsyncedHandled).toBe(true);
    expect(result.current.hasActivePin).toBe(false);
    expect(result.current.notice).toContain("still syncing");

    // Live pin cam-2 at playhead=8, then seek backward to 3 -> switch without throwing RangeError
    act(() => {
      result.current.handleSwitchKey({ code: "Digit2", key: "2" });
    });
    expect(result.current.hasActivePin).toBe(true);
    playhead = 3;
    act(() => {
      result.current.handleSwitchKey({ code: "KeyW", key: "w" });
    });
    expect(result.current.hasActivePin).toBe(true);

    // Paused switch targets shot at playhead=8 (shot-auto-2) and clears stale activeLivePin
    rerender({ path: PROJECT_PATH, playing: false });
    playhead = 8;
    act(() => {
      result.current.handleSwitchKey({ code: "KeyG", key: "g" });
    });
    expect(result.current.hasActivePin).toBe(false);
    expect(result.current.activeShot?.shotId).toBe("shot-auto-2");
    expect(result.current.activeShot?.origin).toBe("pinned");

    // Unpin restores origin="auto", layout-matching reason="layout_override", and canMarkReviewed=true
    act(() => {
      result.current.toggleShotPin("shot-auto-2");
    });
    expect(result.current.activeShot?.origin).toBe("auto");
    expect(result.current.activeShot?.reason).toBe("layout_override");
    expect(result.current.inspector.canMarkReviewed).toBe(true);

    // Race check: ep-a -> ep-b (aborted before settling) -> ep-a shows loading=true while fresh fetch runs
    camBSynced = true;
    rerender({ path: "/episodes/ep-b/episode.sharecut", playing: false });
    rerender({ path: PROJECT_PATH, playing: false });
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
      await result.current.refresh();
    });
    expect(result.current.cameras[0]?.synced).toBe(true);
  });

  it("creates distinct paused manual shots at uncovered playhead positions without overwriting earlier shots", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: makeSyncedTwoCams(),
    });

    let playhead = 0;
    const { result } = renderHook(() =>
      useVideoProgram({
        enabled: true,
        projectPath: PROJECT_PATH,
        isPlaying: false,
        durationSec: 60,
        initialMode: "manual",
        getPlayheadSec: () => playhead,
      }),
    );

    await waitFor(() => expect(result.current.visible).toBe(true));

    act(() => {
      result.current.triggerCameraAngle(0);
    });
    expect(result.current.shots).toHaveLength(1);
    expect(result.current.shots[0]).toMatchObject({
      startSec: 0,
      endSec: 4,
      cameraId: "cam-1",
    });

    // At 4s (exact non-episode-end tail of shot 1) -> appends shot 2 instead of overwriting shot 1
    playhead = 4;
    act(() => {
      result.current.triggerCameraAngle(1);
    });
    expect(result.current.shots).toHaveLength(2);
    expect(result.current.shots[1]).toMatchObject({
      startSec: 4,
      endSec: 8,
      cameraId: "cam-2",
    });

    // At 12s -> appends shot 3 (Wide)
    playhead = 12;
    act(() => {
      result.current.triggerWide();
    });
    expect(result.current.shots).toHaveLength(3);
    expect(result.current.shots[2]).toMatchObject({
      startSec: 12,
      endSec: 16,
      layout: "wide",
    });
  });

  it("persists SetProgramMode, PinShot, UnpinShots, SetShotAngle, and MarkShotsReviewed document commands", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: makeSyncedTwoCams(),
    });

    let livePlayhead = 2;
    const { result, rerender } = renderHook(
      ({ isPlaying }: { readonly isPlaying: boolean }) =>
        useVideoProgram({
          enabled: true,
          projectPath: PROJECT_PATH,
          isPlaying,
          durationSec: 20,
          trackSpeakerById: { "t-host": "Host", "t-guest": "Guest" },
          getPlayheadSec: () => livePlayhead,
        }),
      { initialProps: { isPlaying: false } },
    );

    await waitFor(() => expect(result.current.visible).toBe(true));

    act(() => {
      result.current.directTheShow();
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      DocumentCommand.SetProgramMode,
      { mode: "auto" },
    );

    act(() => {
      result.current.setProgramMode("manual");
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      DocumentCommand.SetProgramMode,
      { mode: "manual" },
    );

    act(() => {
      result.current.setProgramMode("assisted");
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      DocumentCommand.SetProgramMode,
      { mode: "auto" },
    );

    const firstShot = result.current.shots[0]!;
    act(() => {
      result.current.reangleShot(firstShot.shotId, "cam-2");
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      DocumentCommand.SetShotAngle,
      { shot_id: firstShot.shotId, cam: "cam-2", also: [] },
    );
    expect(result.current.shots[0]?.cameraId).toBe("cam-2");
    expect(result.current.shots[0]?.origin).toBe("pinned");

    act(() => {
      result.current.toggleShotPin(firstShot.shotId);
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      DocumentCommand.UnpinShots,
      { shot_ids: [firstShot.shotId] },
    );

    act(() => {
      result.current.toggleShotPin(firstShot.shotId);
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      DocumentCommand.PinShot,
      {
        cam: "cam-2",
        start: firstShot.startSec,
        end: firstShot.endSec,
        also: [],
      },
    );

    const secondShot = result.current.shots[1]!;
    act(() => {
      result.current.markShotReviewed(secondShot.shotId);
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      DocumentCommand.MarkShotsReviewed,
      { shot_ids: [secondShot.shotId] },
    );

    act(() => {
      result.current.markAllReviewed();
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      DocumentCommand.MarkShotsReviewed,
      {},
    );

    rerender({ isPlaying: true });
    livePlayhead = 7;
    act(() => {
      result.current.handleSwitchKey({ code: "Digit1", key: "1" });
    });
    livePlayhead = 10.5;
    act(() => {
      result.current.endLivePin();
    });
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      DocumentCommand.PinShot,
      { cam: "cam-1", start: 7, end: 10.5, also: [] },
    );
  });

  it("rolls back optimistic edits on rejection, surfaces error, and guards against superseded or cross-project commands", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: makeSyncedTwoCams(),
    });

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoProgram({
          enabled: true,
          projectPath: path,
          durationSec: 20,
          initialShots: [
            {
              shotId: "shot-1",
              startSec: 0,
              endSec: 5,
              origin: "auto",
              kind: "camera",
              cameraId: "cam-1",
              layout: "single",
              reason: "active_speaker",
              pinned: false,
              reviewed: false,
            },
          ],
        }),
      { initialProps: { path: PROJECT_PATH } },
    );

    await waitFor(() => expect(result.current.visible).toBe(true));

    vi.mocked(submitDocumentCommand).mockRejectedValueOnce(
      new Error("Shot locked by comment"),
    );
    act(() => {
      result.current.reangleShot("shot-1", "cam-2");
    });
    await waitFor(() =>
      expect(result.current.error).toBe("Shot locked by comment"),
    );
    expect(result.current.shots[0]?.cameraId).toBe("cam-1");
    expect(result.current.shots[0]?.origin).toBe("auto");

    // Superseded command failure does not clobber newer optimistic state
    let rejectFirst!: (err: Error) => void;
    vi.mocked(submitDocumentCommand).mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectFirst = reject;
        }),
    );
    act(() => {
      result.current.setProgramMode("manual");
    });
    vi.mocked(submitDocumentCommand).mockResolvedValueOnce({ ok: true });
    act(() => {
      result.current.setProgramMode("auto_director");
    });
    await act(async () => {
      rejectFirst(new Error("Stale command failed"));
      await Promise.resolve();
    });
    expect(result.current.toolbar.programMode).toBe("auto_director");

    // Cross-project switch ignores late rejection from previous project
    let rejectEpA!: (err: Error) => void;
    vi.mocked(submitDocumentCommand).mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectEpA = reject;
        }),
    );
    act(() => {
      result.current.setProgramMode("manual");
    });
    rerender({ path: "/episodes/ep-other/episode.sharecut" });
    await waitFor(() => expect(result.current.visible).toBe(true));
    await act(async () => {
      rejectEpA(new Error("Late ep-a failure"));
      await Promise.resolve();
    });
    expect(result.current.error).toBeNull();
  });
});

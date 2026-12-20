import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchVideoCameras } from "../api";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { useVideoProgram } from "./useVideoProgram";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoCameras: vi.fn(),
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
});

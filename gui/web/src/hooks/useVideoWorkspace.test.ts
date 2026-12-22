import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { seekTransport } from "../commands/seek";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { programShot } from "../test/programFixtures";
import { showEpisode } from "../test/videoReframeFixtures";
import { openStudioFor } from "../video/programShotActions";
import { useVideoWorkspace } from "./useVideoWorkspace";

vi.mock("../commands/seek", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/seek")>()),
  seekTransport: vi.fn(async (sec: number) => {
    useDawStore.setState({ playheadSec: sec });
    return { status: "ok" };
  }),
}));

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  localStorage.clear();
});

describe("useVideoWorkspace", () => {
  it("stays at initialTab and never touches storage when disabled, blank, or guest-scoped", () => {
    const disabled = renderHook(() =>
      useVideoWorkspace({
        enabled: false,
        projectPath: "/tmp/ep1.sharecut",
      }),
    );
    expect(disabled.result.current.activeTab).toBe("monitor");
    act(() => {
      disabled.result.current.selectTab("capture");
    });
    expect(disabled.result.current.activeTab).toBe("monitor");
    expect(localStorage.length).toBe(0);

    const guest = renderHook(() =>
      useVideoWorkspace({
        enabled: true,
        projectPath: "share:tok-1",
      }),
    );
    act(() => {
      guest.result.current.selectTab("export");
    });
    expect(guest.result.current.activeTab).toBe("monitor");
    expect(localStorage.length).toBe(0);

    const blank = renderHook(() =>
      useVideoWorkspace({ enabled: true, projectPath: "   " }),
    );
    act(() => {
      blank.result.current.selectTab("reframe");
    });
    expect(blank.result.current.activeTab).toBe("monitor");
    expect(localStorage.length).toBe(0);
  });

  it("isolates active tab per projectPath and restores persisted selections via storage", () => {
    const ep1 = "/episodes/ep-1/episode.sharecut";
    const ep2 = "/episodes/ep-2/episode.sharecut";

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoWorkspace({ enabled: true, projectPath: path }),
      { initialProps: { path: ep1 } },
    );
    expect(result.current.activeTab).toBe("monitor");

    act(() => {
      result.current.selectTab("overlays");
    });
    expect(result.current.activeTab).toBe("overlays");

    rerender({ path: ep2 });
    expect(result.current.activeTab).toBe("monitor");

    act(() => {
      result.current.selectTab("capture");
    });
    expect(result.current.activeTab).toBe("capture");

    rerender({ path: ep1 });
    expect(result.current.activeTab).toBe("overlays");

    const remounted = renderHook(() =>
      useVideoWorkspace({ enabled: true, projectPath: ep2 }),
    );
    expect(remounted.result.current.activeTab).toBe("capture");
  });

  it("ignores invalid persisted storage values and falls back cleanly", () => {
    const ep = "/episodes/ep-corrupt/episode.sharecut";
    localStorage.setItem(
      `sharecut:video-workspace-tab:${encodeURIComponent(ep)}`,
      "not-a-valid-tab",
    );
    const { result } = renderHook(() =>
      useVideoWorkspace({
        enabled: true,
        projectPath: ep,
        initialTab: "cameras",
      }),
    );
    expect(result.current.activeTab).toBe("cameras");
  });

  it("isolates focused camera and shot per episode and routes Reframe jump actions", () => {
    const ep1 = "/episodes/ep-focus-1/episode.sharecut";
    const ep2 = "/episodes/ep-focus-2/episode.sharecut";

    const disabled = renderHook(() =>
      useVideoWorkspace({ enabled: false, projectPath: ep1 }),
    );
    act(() => {
      disabled.result.current.openReframeForCamera("cam-1");
      disabled.result.current.openReframeForShot("shot-1", "cam-1");
      disabled.result.current.selectCamera("cam-2");
      disabled.result.current.selectShot("shot-2");
    });
    expect(disabled.result.current.focusedCameraId).toBeNull();
    expect(disabled.result.current.focusedShotId).toBeNull();
    expect(disabled.result.current.activeTab).toBe("monitor");

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoWorkspace({ enabled: true, projectPath: path }),
      { initialProps: { path: ep1 } },
    );
    expect(result.current.focusedCameraId).toBeNull();
    expect(result.current.focusedShotId).toBeNull();

    act(() => {
      result.current.openReframeForCamera("  cam-b  ");
    });
    expect(result.current.activeTab).toBe("reframe");
    expect(result.current.focusedCameraId).toBe("cam-b");
    expect(result.current.focusedShotId).toBeNull();

    rerender({ path: ep2 });
    expect(result.current.activeTab).toBe("monitor");
    expect(result.current.focusedCameraId).toBeNull();
    expect(result.current.focusedShotId).toBeNull();

    act(() => {
      result.current.openReframeForShot("shot-7", "cam-c");
    });
    expect(result.current.activeTab).toBe("reframe");
    expect(result.current.focusedShotId).toBe("shot-7");
    expect(result.current.focusedCameraId).toBe("cam-c");

    rerender({ path: ep1 });
    expect(result.current.activeTab).toBe("reframe");
    expect(result.current.focusedCameraId).toBe("cam-b");
    expect(result.current.focusedShotId).toBeNull();

    act(() => {
      result.current.selectCamera(null);
      result.current.selectShot("shot-9");
    });
    expect(result.current.focusedCameraId).toBeNull();
    expect(result.current.focusedShotId).toBe("shot-9");

    act(() => {
      result.current.openMonitorForCamera("  cam-z ");
    });
    expect(result.current.activeTab).toBe("monitor");
    expect(result.current.focusedCameraId).toBe("cam-z");
  });

  it("goes to a shot opened in Reframe, and drops it when the playhead has left it since", () => {
    const path = "/episodes/ep-shots.sharecut";
    showEpisode(path, {
      shots: [
        programShot("shot-1", 0, 5, "cam-a"),
        programShot("shot-2", 5, 10, "cam-a"),
      ],
    });
    useDawStore.setState({
      playheadSec: 2,
      programSession: emptyProgramSession(path),
    });
    vi.mocked(seekTransport).mockClear();
    const { result } = renderHook(() =>
      useVideoWorkspace({ enabled: true, projectPath: path }),
    );
    act(() => result.current.openReframeForShot("shot-1", "cam-a"));
    expect(seekTransport).not.toHaveBeenCalled();
    const open = () =>
      act(() =>
        openStudioFor({ tab: "reframe", shotId: "shot-2", cameraId: "cam-a" }),
      );
    open();
    expect(seekTransport).toHaveBeenLastCalledWith(5, null);

    act(() => useDawStore.setState({ playheadSec: 1 }));
    act(() => result.current.selectTab("reframe"));
    expect(result.current.focusedShotId).toBe("shot-2");
    open();
    expect(seekTransport).toHaveBeenCalledTimes(2);

    act(() => useDawStore.setState({ playheadSec: 7 }));
    act(() => result.current.selectTab("monitor"));
    act(() => result.current.selectTab("reframe"));
    expect(result.current.focusedShotId).toBe("shot-2");
    for (const back of [
      () => result.current.selectTab("reframe"),
      () => result.current.openReframeForCamera("cam-a"),
    ]) {
      open();
      act(() => result.current.selectTab("monitor"));
      act(() => useDawStore.setState({ playheadSec: 1 }));
      act(back);
      expect(result.current.focusedShotId).toBeNull();
      expect(useDawStore.getState().playheadSec).toBe(1);
    }
  });

  it("keeps the last shot picked with the playhead at the end of the show", () => {
    const path = "/episodes/ep-end.sharecut";
    showEpisode(path, {
      shots: [
        programShot("shot-1", 0, 50, "cam-a"),
        programShot("shot-2", 50, 60, "cam-a"),
      ],
    });
    useDawStore.setState({
      playheadSec: 60,
      programSession: emptyProgramSession(path),
    });
    vi.mocked(seekTransport).mockClear();
    const { result } = renderHook(() =>
      useVideoWorkspace({ enabled: true, projectPath: path }),
    );
    const back = () => {
      act(() => result.current.selectTab("monitor"));
      act(() => result.current.selectTab("reframe"));
    };
    act(() => result.current.openReframeForShot("shot-2", "cam-a"));
    expect(seekTransport).not.toHaveBeenCalled();
    back();
    expect(result.current.focusedShotId).toBe("shot-2");
    act(() => result.current.selectShot("shot-1"));
    back();
    expect(result.current.focusedShotId).toBeNull();
  });
});

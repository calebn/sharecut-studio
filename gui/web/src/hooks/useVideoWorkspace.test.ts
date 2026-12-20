import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useVideoWorkspace } from "./useVideoWorkspace";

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
});

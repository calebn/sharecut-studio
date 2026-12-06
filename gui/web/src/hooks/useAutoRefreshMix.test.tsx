import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cancelRenderPreview } from "../api";
import { runPointerCommand } from "../commands/pointer";
import { useDawStore } from "../state/dawStore";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../test/fixtures";
import type { ProjectView } from "../types/project";
import { AUTO_MIX_PREF_KEY } from "./autoMixPref";
import { AUTO_MIX_DEBOUNCE_MS, useAutoRefreshMix } from "./useAutoRefreshMix";

vi.mock("../commands/pointer", () => ({ runPointerCommand: vi.fn() }));
vi.mock("../api", () => ({
  cancelRenderPreview: vi.fn(() => Promise.resolve()),
}));

function projectWith(
  renderStatus: Record<string, unknown>,
  stale = true,
): ProjectView {
  return minimalProject({
    tracks: [sampleTrack({ id: "t1", stem_is_fresh: !stale })],
    render_status: {
      needs_rerender: stale,
      reconciliation: { stale: false },
      premix: { exists: true, stale_vs_stems: stale },
      ...renderStatus,
    },
  });
}

const edit = (id: string) =>
  projectWith({
    invalidations: [
      {
        id,
        track_ids: ["t1"],
        timeline_start: null,
        timeline_end: null,
        reason: "cut",
        at: "2026-10-14T00:00:00Z",
      },
    ],
  });

function showProject(project: ProjectView) {
  act(() => {
    useDawStore.getState().setProject(project);
  });
}

describe("useAutoRefreshMix", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(runPointerCommand).mockClear();
    vi.mocked(cancelRenderPreview).mockReset();
    vi.mocked(cancelRenderPreview).mockResolvedValue(undefined);
    useDawStore.getState().hydrate("/tmp/p.json", projectWith({}, false));
    useDawStore.setState({
      guestMode: null,
      shareCapabilities: null,
      renderPreviewBusy: false,
      renderPreviewManual: false,
      renderPreviewOwnJobId: null,
      pipelineJob: null,
      activityJob: null,
    });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("rebuilds a mix that an edit left behind, with no click, right away", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
    expect(runPointerCommand).toHaveBeenCalledWith("render.refreshMix", {
      auto: true,
    });
  });

  it("cancels an in-flight auto rebuild once and coalesces a rapid burst into one trailing rebuild", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);

    // Simulate the host render_preview job becoming active (both renderBusy and slotBusy).
    act(() => {
      const store = useDawStore.getState();
      store.setRenderPreviewBusy(true, false);
      store.setRenderPreviewOwnJobId("job-1");
      useDawStore.setState({
        activityJob: pipelineJobSnapshot({
          id: "job-1",
          kind: "render_preview",
          status: "running",
        }),
      });
    });

    act(() => {
      vi.advanceTimersByTime(200);
    });
    showProject(edit("e2"));
    expect(cancelRenderPreview).toHaveBeenCalledTimes(1);
    expect(cancelRenderPreview).toHaveBeenCalledWith("/tmp/p.json", "job-1");
    expect(runPointerCommand).toHaveBeenCalledTimes(1);

    // A third edit before job-1 ends extends the burst window without re-cancelling job-1.
    act(() => {
      vi.advanceTimersByTime(100);
    });
    showProject(edit("e3"));
    expect(cancelRenderPreview).toHaveBeenCalledTimes(1);

    // Job-1 finishes cancelled and frees the slot.
    act(() => {
      useDawStore.setState({
        activityJob: pipelineJobSnapshot({
          id: "job-1",
          kind: "render_preview",
          status: "cancelled",
        }),
      });
      useDawStore.getState().setRenderPreviewBusy(false);
    });

    // Trailing debounce coalesces e2 and e3 into one rebuild 1.5 s later.
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS - 1);
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(2);
  });

  it("cancels an auto rebuild once its job id lands if a newer edit arrived during start", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);

    act(() => {
      const store = useDawStore.getState();
      store.setRenderPreviewBusy(true, false);
      store.setRenderPreviewOwnJobId(null);
    });
    showProject(edit("e2"));
    expect(cancelRenderPreview).not.toHaveBeenCalled();

    act(() => {
      useDawStore.getState().setRenderPreviewOwnJobId("job-late");
    });
    expect(cancelRenderPreview).toHaveBeenCalledTimes(1);
    expect(cancelRenderPreview).toHaveBeenCalledWith("/tmp/p.json", "job-late");
  });

  it("coalesces a burst of edits after a fast leading-edge rebuild into one trailing rebuild", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);

    // Fast rebuild finishes and leaves the mix fresh within the cooldown window.
    act(() => {
      vi.advanceTimersByTime(100);
    });
    showProject(projectWith({}, false));

    // Rapid follow-up edits inside the cooldown coalesce into one trailing rebuild.
    act(() => {
      vi.advanceTimersByTime(150);
    });
    showProject(edit("e2"));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);

    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS - 200);
    });
    showProject(edit("e3"));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);

    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS - 1);
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(2);
  });

  it("fires a quiet edit immediately again once the cooldown has elapsed", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);

    showProject(projectWith({}, false));
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });

    showProject(edit("e2"));
    expect(runPointerCommand).toHaveBeenCalledTimes(2);
  });

  it("opens a project with no mix and builds it immediately", () => {
    useDawStore
      .getState()
      .hydrate("/tmp/p.json", projectWith({ premix: { exists: false } }));
    renderHook(() => useAutoRefreshMix(true));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
  });

  it("waits for a running manual rebuild without cancelling it, then rebuilds for the newer change", () => {
    renderHook(() => useAutoRefreshMix(true));
    act(() => {
      const store = useDawStore.getState();
      store.setRenderPreviewBusy(true, true);
      store.setRenderPreviewOwnJobId("manual-1");
    });
    showProject(edit("e2"));
    expect(cancelRenderPreview).not.toHaveBeenCalled();
    expect(runPointerCommand).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(200);
    });
    act(() => useDawStore.getState().setRenderPreviewBusy(false));
    expect(runPointerCommand).not.toHaveBeenCalled();

    // Cooldown counts from when e2 arrived, not a fresh 1.5 s after renderBusy clears.
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS - 201);
    });
    expect(runPointerCommand).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
    expect(cancelRenderPreview).not.toHaveBeenCalled();
  });

  it("waits for a busy pipeline slot job before rebuilding", () => {
    useDawStore.setState({
      pipelineJob: pipelineJobSnapshot({
        id: "pipe-1",
        kind: "pipeline",
        status: "running",
      }),
    });
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(runPointerCommand).not.toHaveBeenCalled();

    act(() => {
      useDawStore.setState({
        pipelineJob: pipelineJobSnapshot({
          id: "pipe-1",
          kind: "pipeline",
          status: "ok",
        }),
      });
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
  });

  it("swallows cancel network errors without unhandled rejection", async () => {
    vi.mocked(cancelRenderPreview).mockRejectedValueOnce(
      new Error("network down"),
    );
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    act(() => {
      const store = useDawStore.getState();
      store.setRenderPreviewBusy(true, false);
      store.setRenderPreviewOwnJobId("job-err");
    });
    showProject(edit("e2"));
    expect(cancelRenderPreview).toHaveBeenCalledWith("/tmp/p.json", "job-err");
    await Promise.resolve();
  });

  it("does not retry a state the rebuild already tried and could not clear", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
    act(() => useDawStore.getState().setRenderPreviewBusy(true));
    act(() => useDawStore.getState().setRenderPreviewBusy(false));
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS * 4);
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
  });

  it("rebuilds again when the same kind of change comes after the mix went fresh", () => {
    renderHook(() => useAutoRefreshMix(true));
    const volumeChange = () =>
      projectWith({ premix: { exists: true, stale_vs_mix: true } }, false);
    showProject(volumeChange());
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
    showProject(projectWith({}, false));
    showProject(volumeChange());
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(2);
  });

  it("stays paused while the browser preference is off", () => {
    window.localStorage.setItem(AUTO_MIX_PREF_KEY, "off");
    try {
      renderHook(() => useAutoRefreshMix(true));
      showProject(edit("e1"));
      act(() => {
        vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS * 2);
      });
      expect(runPointerCommand).not.toHaveBeenCalled();
    } finally {
      window.localStorage.removeItem(AUTO_MIX_PREF_KEY);
    }
  });

  it("leaves a fresh mix and a disabled hook alone", () => {
    const { rerender } = renderHook(({ on }) => useAutoRefreshMix(on), {
      initialProps: { on: true },
    });
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS * 2);
    });
    rerender({ on: false });
    showProject(edit("e1"));
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS * 2);
    });
    expect(runPointerCommand).not.toHaveBeenCalled();
  });

  it("blocks guest viewer and commenter shares from auto-rebuilding", () => {
    for (const [guestMode, shareCapabilities] of [
      ["view", ["play"]],
      ["comment", ["play", "comment", "suggest"]],
    ] as const) {
      useDawStore.getState().hydrate("share:tok123", projectWith({}, false));
      useDawStore.setState({
        guestMode,
        shareCapabilities: [...shareCapabilities],
      });
      const { unmount } = renderHook(() => useAutoRefreshMix(true));
      showProject(edit("e1"));
      act(() => {
        vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS * 2);
      });
      expect(runPointerCommand).not.toHaveBeenCalled();
      unmount();
    }
  });

  it("rebuilds once when the track comes back after emptying the project", () => {
    renderHook(() => useAutoRefreshMix(true));
    const emptied = minimalProject({
      tracks: [],
      render_status: {
        needs_rerender: true,
        reconciliation: { stale: false },
        premix: { exists: true, stale_vs_mix: true },
      },
    });
    showProject(emptied);
    expect(runPointerCommand).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS - 100);
    });
    showProject(
      projectWith({ premix: { exists: true, stale_vs_mix: true } }, false),
    );
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
  });

  it("never rebuilds a mix that is fresh while only the transcript is out of date", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(
      projectWith(
        {
          reconciliation: { stale: true, pending: false, auto: true },
          premix: { exists: true, stale_vs_stems: false },
        },
        false,
      ),
    );
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS * 20);
    });
    expect(runPointerCommand).not.toHaveBeenCalled();
  });

  it("resets cooldown, cancel tracking, and pending timers on project switch and unmount", () => {
    const { unmount } = renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);

    // Queue a trailing debounce timer during cooldown, then switch projects before it fires.
    showProject(projectWith({}, false));
    showProject(edit("e2"));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);

    // Project B opens stale: epoch switch cancels A's timer and resets cooldown so B builds immediately.
    act(() => {
      useDawStore.getState().hydrate("/tmp/other.json", edit("b1"));
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(2);

    // Queue another trailing debounce timer on B, then unmount before it fires.
    showProject(projectWith({}, false));
    showProject(edit("b2"));
    unmount();
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS * 2);
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(2);
  });

  it("rebuilds if an edit cancels an in-flight auto rebuild and Undo restores the cancelled key", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);

    act(() => {
      const store = useDawStore.getState();
      store.setRenderPreviewBusy(true, false);
      store.setRenderPreviewOwnJobId("auto-1");
    });

    // Follow-up edit cancels auto-1; user then undoes back to e1 before auto-1 clears.
    showProject(edit("e2"));
    expect(cancelRenderPreview).toHaveBeenCalledTimes(1);
    expect(cancelRenderPreview).toHaveBeenCalledWith("/tmp/p.json", "auto-1");

    showProject(edit("e1"));
    act(() => {
      useDawStore.getState().setRenderPreviewBusy(false);
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(1);

    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(2);
  });
});

import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cancelRenderPreview } from "../api";
import { executePointerCommand } from "../commands/pointer";
import { _resetMixLanesForTests } from "../commands/trackMix";
import { useDawStore } from "../state/dawStore";
import { trackEditSave } from "../state/documentSendOrder";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../test/fixtures";
import type { HistoryEntryId, ProjectView } from "../types/project";
import { AUTO_MIX_PREF_KEY, setAutoMixPaused } from "./autoMixPref";
import {
  AUTO_MIX_BUSY_WAIT_MS,
  AUTO_MIX_DEBOUNCE_MS,
  AUTO_MIX_RETRY_MS,
  useAutoRefreshMix,
} from "./useAutoRefreshMix";

vi.mock("../commands/pointer", () => ({
  executePointerCommand: vi.fn(() => Promise.resolve({ status: "ok" })),
}));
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

const settled = () =>
  act(async () => {
    for (let i = 0; i < 5; i += 1) await Promise.resolve();
  });

async function runRetries() {
  for (const delay of AUTO_MIX_RETRY_MS) {
    await settled();
    await act(async () => {
      vi.advanceTimersByTime(delay);
    });
  }
  await settled();
}

const muted = (head: string) => {
  const project = projectWith(
    { premix: { exists: true, stale_vs_mix: true } },
    false,
  );
  return {
    ...project,
    history: {
      ...project.history,
      head_id: head as HistoryEntryId,
      edit_head_id: head as HistoryEntryId,
    },
  };
};

function showProject(project: ProjectView) {
  act(() => {
    useDawStore.getState().setProject(project);
  });
}

describe("useAutoRefreshMix", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(executePointerCommand).mockReset();
    vi.mocked(executePointerCommand).mockResolvedValue({ status: "ok" });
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
    _resetMixLanesForTests();
    vi.useRealTimers();
  });

  it("rebuilds a mix that an edit left behind, with no click, right away", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
    expect(executePointerCommand).toHaveBeenCalledWith("render.refreshMix", {
      auto: true,
    });
  });

  it("cancels an in-flight auto rebuild once and coalesces a rapid burst into one trailing rebuild", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);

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
    expect(executePointerCommand).toHaveBeenCalledTimes(1);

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
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(2);
  });

  it("cancels an auto rebuild once its job id lands if a newer edit arrived during start", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);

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
    expect(executePointerCommand).toHaveBeenCalledTimes(1);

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
    expect(executePointerCommand).toHaveBeenCalledTimes(1);

    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS - 200);
    });
    showProject(edit("e3"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);

    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS - 1);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(2);
  });

  it("fires a quiet edit immediately again once the cooldown has elapsed", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);

    showProject(projectWith({}, false));
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });

    showProject(edit("e2"));
    expect(executePointerCommand).toHaveBeenCalledTimes(2);
  });

  it("does not build a mix on its own while originals are freed", () => {
    useDawStore
      .getState()
      .hydrate(
        "/tmp/p.json",
        projectWith({ premix: { exists: false }, released_originals: true }),
      );
    renderHook(() => useAutoRefreshMix(true));
    expect(executePointerCommand).not.toHaveBeenCalled();
  });

  it("opens a project with no mix and builds it immediately", () => {
    useDawStore
      .getState()
      .hydrate("/tmp/p.json", projectWith({ premix: { exists: false } }));
    renderHook(() => useAutoRefreshMix(true));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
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
    expect(executePointerCommand).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(200);
    });
    act(() => useDawStore.getState().setRenderPreviewBusy(false));
    expect(executePointerCommand).not.toHaveBeenCalled();

    // Cooldown counts from when e2 arrived, not a fresh 1.5 s after renderBusy clears.
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS - 201);
    });
    expect(executePointerCommand).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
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
    expect(executePointerCommand).not.toHaveBeenCalled();

    act(() => {
      useDawStore.setState({
        pipelineJob: pipelineJobSnapshot({
          id: "pipe-1",
          kind: "pipeline",
          status: "ok",
        }),
      });
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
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

  it("rebuilds again when a mute lands with the same key while the first rebuild ran", async () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(muted("h1"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
    act(() => useDawStore.getState().setRenderPreviewBusy(true));
    showProject(muted("h2"));
    act(() => useDawStore.getState().setRenderPreviewBusy(false));
    await act(async () => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(2);
  });

  it("does not start a rebuild while a save is on its way", async () => {
    renderHook(() => useAutoRefreshMix(true));
    let finish: () => void = () => {};
    let saving: Promise<void> = Promise.resolve();
    act(() => {
      saving = trackEditSave(
        "/tmp/p.json",
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
      );
    });
    showProject(muted("h1"));
    await act(async () => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS * 2);
    });
    expect(executePointerCommand).not.toHaveBeenCalled();
    await act(async () => {
      finish();
      await saving;
    });
    showProject(muted("h2"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
  });

  it("does not count a busy refusal as a try", async () => {
    vi.mocked(executePointerCommand).mockResolvedValueOnce({
      status: "disabled",
      reason: "Refresh already running",
      outcome: "busy",
    });
    renderHook(() => useAutoRefreshMix(true));
    showProject(muted("h1"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
    await settled();
    await act(async () => {
      vi.advanceTimersByTime(AUTO_MIX_BUSY_WAIT_MS[0] ?? 0);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(2);
    expect(useDawStore.getState().mixRefreshFailed).toBeNull();
  });

  it("retries a rebuild that left the mix behind after 1, 2 and 4 s, then fails once", async () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(muted("h1"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
    let calls = 1;
    for (const delay of AUTO_MIX_RETRY_MS) {
      await settled();
      await act(async () => {
        vi.advanceTimersByTime(delay - 1);
      });
      expect(executePointerCommand).toHaveBeenCalledTimes(calls);
      await act(async () => {
        vi.advanceTimersByTime(1);
      });
      calls += 1;
      expect(executePointerCommand).toHaveBeenCalledTimes(calls);
    }
    await settled();
    expect(useDawStore.getState().mixRefreshFailed).toMatchObject({
      editHead: "h1",
    });
    expect(useDawStore.getState().statusAnnouncement).toContain(
      "Couldn't update mix",
    );
    await act(async () => {
      vi.advanceTimersByTime(60_000);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(calls);
  });

  it("starts over with fresh tries for a new edit", async () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(muted("h1"));
    await runRetries();
    expect(useDawStore.getState().mixRefreshFailed).not.toBeNull();
    showProject(muted("h2"));
    expect(useDawStore.getState().mixRefreshFailed).toBeNull();
    await act(async () => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(
      AUTO_MIX_RETRY_MS.length + 2,
    );
  });

  it("counts a failed rebuild and fails after the same three retries", async () => {
    vi.mocked(executePointerCommand).mockResolvedValue({
      status: "disabled",
      reason: "Render preview failed",
      told: true,
      outcome: "failed",
    });
    renderHook(() => useAutoRefreshMix(true));
    showProject(muted("h1"));
    await runRetries();
    expect(useDawStore.getState().mixRefreshFailed?.reason).toBe(
      "Render preview failed",
    );
    expect(executePointerCommand).toHaveBeenCalledTimes(4);
  });

  it("tries again with fresh tries once the failure is cleared", async () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(muted("h1"));
    await runRetries();
    expect(executePointerCommand).toHaveBeenCalledTimes(4);
    act(() => useDawStore.getState().setMixRefreshFailed(null));
    await act(async () => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(5);
  });

  it("rebuilds again when the same kind of change comes after the mix went fresh", () => {
    renderHook(() => useAutoRefreshMix(true));
    const volumeChange = () =>
      projectWith({ premix: { exists: true, stale_vs_mix: true } }, false);
    showProject(volumeChange());
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
    showProject(projectWith({}, false));
    showProject(volumeChange());
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(2);
  });

  it("does not relaunch a render the user cancelled until a new edit", async () => {
    vi.mocked(executePointerCommand).mockResolvedValueOnce({
      status: "disabled",
      reason: "Render preview cancelled",
      told: true,
      outcome: "cancelled",
    });
    renderHook(() => useAutoRefreshMix(true));
    showProject(muted("h1"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
    await settled();
    await act(async () => {
      vi.advanceTimersByTime(60_000);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().mixRefreshFailed).toBeNull();
    showProject(muted("h2"));
    await act(async () => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(2);
  });

  it("does not auto-run again after the user cancelled a manual render", async () => {
    renderHook(() => useAutoRefreshMix(true));
    act(() => {
      const store = useDawStore.getState();
      store.setRenderPreviewBusy(true, true);
      store.setRenderPreviewOwnJobId("manual-1");
    });
    showProject(muted("h1"));
    act(() => {
      const store = useDawStore.getState();
      store.setRenderPreviewCancelledJob("manual-1");
      store.setRenderPreviewBusy(false);
    });
    await act(async () => {
      vi.advanceTimersByTime(60_000);
    });
    expect(executePointerCommand).not.toHaveBeenCalled();
    showProject(muted("h2"));
    await act(async () => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
  });

  it("waits with a growing backoff on a busy server, then says it could not update", async () => {
    vi.mocked(executePointerCommand).mockResolvedValue({
      status: "disabled",
      reason: "Pipeline busy",
      outcome: "busy",
    });
    renderHook(() => useAutoRefreshMix(true));
    showProject(muted("h1"));
    for (const wait of AUTO_MIX_BUSY_WAIT_MS) {
      await settled();
      await act(async () => {
        vi.advanceTimersByTime(wait);
      });
    }
    await settled();
    expect(executePointerCommand).toHaveBeenCalledTimes(
      AUTO_MIX_BUSY_WAIT_MS.length + 1,
    );
    expect(useDawStore.getState().mixRefreshFailed?.reason).toMatch(
      /busy|using/i,
    );
    await act(async () => {
      vi.advanceTimersByTime(120_000);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(
      AUTO_MIX_BUSY_WAIT_MS.length + 1,
    );
  });

  it("drops a failure from another project when the project changes", async () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(muted("h1"));
    await runRetries();
    expect(useDawStore.getState().mixRefreshFailed).not.toBeNull();
    act(() => {
      useDawStore.getState().hydrate("/tmp/other.json", projectWith({}, false));
    });
    expect(useDawStore.getState().mixRefreshFailed).toBeNull();
  });

  it("clears a failure when auto-mix is paused and rebuilds when it is turned back on", async () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(muted("h1"));
    await runRetries();
    expect(useDawStore.getState().mixRefreshFailed).not.toBeNull();
    act(() => setAutoMixPaused(true));
    expect(useDawStore.getState().mixRefreshFailed).toBeNull();
    const before = vi.mocked(executePointerCommand).mock.calls.length;
    act(() => setAutoMixPaused(false));
    await act(async () => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(before + 1);
    window.localStorage.removeItem(AUTO_MIX_PREF_KEY);
  });

  it("starts exactly one run when the failure is cleared for a retry", async () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(muted("h1"));
    await runRetries();
    const before = vi.mocked(executePointerCommand).mock.calls.length;
    act(() => useDawStore.getState().setMixRefreshFailed(null));
    await act(async () => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(before + 1);
  });

  it("stays paused while the browser preference is off", () => {
    window.localStorage.setItem(AUTO_MIX_PREF_KEY, "off");
    try {
      renderHook(() => useAutoRefreshMix(true));
      showProject(edit("e1"));
      act(() => {
        vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS * 2);
      });
      expect(executePointerCommand).not.toHaveBeenCalled();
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
    expect(executePointerCommand).not.toHaveBeenCalled();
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
      expect(executePointerCommand).not.toHaveBeenCalled();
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
    expect(executePointerCommand).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS - 100);
    });
    showProject(
      projectWith({ premix: { exists: true, stale_vs_mix: true } }, false),
    );
    expect(executePointerCommand).toHaveBeenCalledTimes(1);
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
    expect(executePointerCommand).not.toHaveBeenCalled();
  });

  it("resets cooldown, cancel tracking, and pending timers on project switch and unmount", () => {
    const { unmount } = renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);

    // Queue a trailing debounce timer during cooldown, then switch projects before it fires.
    showProject(projectWith({}, false));
    showProject(edit("e2"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);

    // Project B opens stale: epoch switch cancels A's timer and resets cooldown so B builds immediately.
    act(() => {
      useDawStore.getState().hydrate("/tmp/other.json", edit("b1"));
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(2);

    // Queue another trailing debounce timer on B, then unmount before it fires.
    showProject(projectWith({}, false));
    showProject(edit("b2"));
    unmount();
    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS * 2);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(2);
  });

  it("rebuilds if an edit cancels an in-flight auto rebuild and Undo restores the cancelled key", () => {
    renderHook(() => useAutoRefreshMix(true));
    showProject(edit("e1"));
    expect(executePointerCommand).toHaveBeenCalledTimes(1);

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
    expect(executePointerCommand).toHaveBeenCalledTimes(1);

    act(() => {
      vi.advanceTimersByTime(AUTO_MIX_DEBOUNCE_MS);
    });
    expect(executePointerCommand).toHaveBeenCalledTimes(2);
  });
});

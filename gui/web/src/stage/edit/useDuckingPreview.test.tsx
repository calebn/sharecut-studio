import { act, render, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  applyDuckingCommand,
  type DuckingPlan,
  loadPipelineConfig,
  previewDucking,
  putPipelineConfig,
} from "../../api";
import { apiFetch } from "../../api/http";
import { clearRegisteredCommands, execute } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { duckingReplanCount } from "../../state/duckingReplan";
import { minimalProject } from "../../test/fixtures";
import { pipelineConfig } from "../../test/pipelineConfigFixture";
import type { HistoryEntryId } from "../../types/project";
import { ApiError } from "../../utils/apiError";
import {
  DUCKING_PREVIEW_DEBOUNCE_MS,
  type DuckingPreview,
  useDuckingPreview,
} from "./useDuckingPreview";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  previewDucking: vi.fn(),
  applyDuckingCommand: vi.fn(),
}));

vi.mock("../../api/http", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/http")>()),
  apiFetch: vi.fn(),
}));

const plan = (
  changed: boolean,
  replacedEarlierDips = 0,
  planToken = "t",
): DuckingPlan => ({
  planToken,
  depthDb: -18,
  tracks: [{ trackId: "m", changed, replacedEarlierDips, simplified: false }],
});

const settle = async (ms = DUCKING_PREVIEW_DEBOUNCE_MS) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
};

function moveHistoryTo(head: string) {
  const project = useDawStore.getState().project;
  if (!project) throw new Error("no project");
  act(() => {
    useDawStore.getState().hydrate("/tmp/ep.json", {
      ...project,
      history: { ...project.history, head_id: head as HistoryEntryId },
    });
  });
}

describe("useDuckingPreview", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(previewDucking).mockReset();
    useDawStore.getState().hydrate("/tmp/ep.json", minimalProject());
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("waits out the debounce, then reports a plan that writes first dips as ready", async () => {
    vi.mocked(previewDucking).mockResolvedValue(plan(true));
    const { result } = renderHook(() => useDuckingPreview(true));
    expect(result.current).toEqual({ kind: "checking" });
    await settle(DUCKING_PREVIEW_DEBOUNCE_MS - 1);
    expect(previewDucking).not.toHaveBeenCalled();
    await settle(1);
    expect(previewDucking).toHaveBeenCalledExactlyOnceWith(
      "/tmp/ep.json",
      expect.any(AbortSignal),
    );
    expect(result.current).toEqual({ kind: "ready", plan: plan(true) });
  });

  it("calls a plan that would replace earlier dips stale, and one that changes nothing current", async () => {
    vi.mocked(previewDucking).mockResolvedValueOnce(plan(true, 3));
    const { result } = renderHook(() => useDuckingPreview(true));
    await settle();
    expect(result.current.kind).toBe("stale");
    vi.mocked(previewDucking).mockResolvedValueOnce(plan(false, 3));
    moveHistoryTo("hist_2");
    await settle();
    expect(result.current.kind).toBe("current");
  });

  it("plans again once, after a burst of edits, not once per edit", async () => {
    vi.mocked(previewDucking).mockResolvedValue(plan(false));
    renderHook(() => useDuckingPreview(true));
    await settle();
    expect(previewDucking).toHaveBeenCalledTimes(1);
    moveHistoryTo("hist_2");
    await settle(DUCKING_PREVIEW_DEBOUNCE_MS / 2);
    moveHistoryTo("hist_3");
    await settle(DUCKING_PREVIEW_DEBOUNCE_MS);
    expect(previewDucking).toHaveBeenCalledTimes(2);
  });

  it("drops a late answer for an episode that has moved on", async () => {
    let late: (p: DuckingPlan) => void = () => {};
    vi.mocked(previewDucking)
      .mockReturnValueOnce(
        new Promise((resolve) => {
          late = resolve;
        }),
      )
      .mockResolvedValueOnce(plan(false));
    const { result } = renderHook(() => useDuckingPreview(true));
    await settle();
    moveHistoryTo("hist_2");
    await settle();
    expect(result.current.kind).toBe("current");
    await act(async () => late(plan(true, 2)));
    expect(result.current.kind).toBe("current");
  });

  it.each([
    ["ducking_no_targets", 400, "none"],
    ["ducking_no_dialogue_activity", 400, "silent"],
    ["document_conflict", 409, "changed"],
  ])("maps a %s refusal to %s", async (code, status, kind) => {
    vi.mocked(previewDucking).mockRejectedValue(
      new ApiError("x", code, status),
    );
    const { result } = renderHook(() => useDuckingPreview(true));
    await settle();
    expect(result.current).toEqual({ kind });
  });

  it("calls any other failure unreachable, so the host can still duck", async () => {
    vi.mocked(previewDucking).mockRejectedValue(new Error("offline"));
    const { result } = renderHook(() => useDuckingPreview(true));
    await settle();
    expect(result.current).toEqual({ kind: "unreachable" });
  });

  it("shows a host refusal that is not a state of the episode as its own message, not as unreachable", async () => {
    vi.mocked(previewDucking).mockRejectedValue(
      new ApiError("Too many dips.", "ducking_too_many_points", 400),
    );
    const { result } = renderHook(() => useDuckingPreview(true));
    await settle();
    expect(result.current).toEqual({
      kind: "refused",
      message: "Too many dips.",
    });
  });

  it("aborts a dry run that a newer one supersedes", async () => {
    vi.mocked(previewDucking).mockReturnValue(new Promise(() => {}));
    renderHook(() => useDuckingPreview(true));
    await settle();
    const first = vi.mocked(previewDucking).mock.calls[0]?.[1];
    expect(first?.aborted).toBe(false);
    moveHistoryTo("hist_2");
    expect(first?.aborted).toBe(true);
  });

  it("re-checks on a stale token: a new dry run runs and the row holds the fresh token", async () => {
    clearRegisteredCommands();
    registerDawCommands();
    vi.mocked(applyDuckingCommand).mockReset();
    vi.mocked(previewDucking).mockResolvedValueOnce(plan(true, 0, "old"));
    const { result } = renderHook(() => useDuckingPreview(true));
    await settle();
    expect(result.current).toEqual({
      kind: "ready",
      plan: plan(true, 0, "old"),
    });

    // The plan moved without the history head moving: the host refuses the token.
    vi.mocked(applyDuckingCommand).mockRejectedValue(
      new ApiError("The project changed", "document_conflict", 409),
    );
    vi.mocked(previewDucking).mockResolvedValueOnce(plan(true, 0, "fresh"));
    await act(async () => {
      await execute(
        "track.duckUnderSpeech",
        { planToken: "old" },
        { skipWhen: true },
      );
    });
    expect(result.current).toEqual({ kind: "checking" });
    await settle();
    expect(previewDucking).toHaveBeenCalledTimes(2);
    expect(result.current).toEqual({
      kind: "ready",
      plan: plan(true, 0, "fresh"),
    });
  });

  it("also runs a new dry run when the apply is refused for a reason other than a stale token", async () => {
    clearRegisteredCommands();
    registerDawCommands();
    vi.mocked(applyDuckingCommand).mockReset();
    vi.mocked(previewDucking).mockResolvedValueOnce(plan(true, 0, "old"));
    const { result } = renderHook(() => useDuckingPreview(true));
    await settle();
    expect(previewDucking).toHaveBeenCalledTimes(1);

    vi.mocked(applyDuckingCommand).mockRejectedValue(
      new ApiError("Too many dips.", "ducking_too_many_points", 422),
    );
    vi.mocked(previewDucking).mockResolvedValueOnce(plan(true, 0, "fresh"));
    await act(async () => {
      await execute(
        "track.duckUnderSpeech",
        { planToken: "old" },
        { skipWhen: true },
      );
    });
    await settle();
    expect(previewDucking).toHaveBeenCalledTimes(2);
    expect(result.current).toEqual({
      kind: "ready",
      plan: plan(true, 0, "fresh"),
    });
  });

  it("sends nothing while disabled", async () => {
    renderHook(() => useDuckingPreview(false));
    await settle(DUCKING_PREVIEW_DEBOUNCE_MS * 3);
    expect(previewDucking).not.toHaveBeenCalled();
  });

  it("resets synchronously on re-enable with zero stale frame before effects run", async () => {
    vi.mocked(previewDucking).mockResolvedValue(plan(true, 0, "first"));
    const rendered: DuckingPreview[] = [];
    function Probe({ enabled }: { enabled: boolean }) {
      const value = useDuckingPreview(enabled);
      rendered.push(value);
      return null;
    }

    const { rerender } = render(<Probe enabled />);
    await settle();
    expect(rendered[rendered.length - 1]).toEqual({
      kind: "ready",
      plan: plan(true, 0, "first"),
    });

    rendered.length = 0;
    rerender(<Probe enabled={false} />);
    expect(rendered.every((item) => item.kind === "checking")).toBe(true);

    vi.mocked(previewDucking).mockResolvedValue(plan(true, 0, "second"));
    rendered.length = 0;
    rerender(<Probe enabled />);
    expect(rendered[0]).toEqual({ kind: "checking" });
    expect(rendered.some((item) => item.kind === "ready")).toBe(false);

    await settle();
    expect(rendered[rendered.length - 1]).toEqual({
      kind: "ready",
      plan: plan(true, 0, "second"),
    });
  });

  it("re-runs dry run when putPipelineConfig changes music_under_vo_db or resets, not on tighten edits", async () => {
    vi.mocked(previewDucking)
      .mockResolvedValueOnce(plan(true, 0, "p1"))
      .mockResolvedValueOnce(plan(true, 0, "p2"))
      .mockResolvedValueOnce(plan(true, 0, "p3"));
    const { result } = renderHook(() => useDuckingPreview(true));
    await settle();
    expect(previewDucking).toHaveBeenCalledTimes(1);
    expect(result.current).toEqual({
      kind: "ready",
      plan: plan(true, 0, "p1"),
    });

    const initialCfg = pipelineConfig({
      config: {
        mix: { music_under_vo_db: -18 },
        tighten: { max_pause_sec: 1.2 },
      },
    });
    vi.mocked(apiFetch).mockResolvedValueOnce(Response.json(initialCfg));
    await loadPipelineConfig("/tmp/ep.json");

    // Editing an unrelated param on the full working set must not re-run ducking.
    const countBeforeTighten = duckingReplanCount();
    vi.mocked(apiFetch).mockResolvedValueOnce(
      Response.json(
        pipelineConfig({
          config: {
            mix: { music_under_vo_db: -18 },
            tighten: { max_pause_sec: 2.0 },
          },
        }),
      ),
    );
    await act(async () => {
      await putPipelineConfig("/tmp/ep.json", {
        config: {
          mix: { music_under_vo_db: -18 },
          tighten: { max_pause_sec: 2.0 },
        },
      });
    });
    await settle();
    expect(duckingReplanCount()).toBe(countBeforeTighten);
    expect(previewDucking).toHaveBeenCalledTimes(1);

    // Updating music_under_vo_db triggers a replan.
    vi.mocked(apiFetch).mockResolvedValueOnce(
      Response.json(
        pipelineConfig({
          config: {
            mix: { music_under_vo_db: -12 },
            tighten: { max_pause_sec: 2.0 },
          },
        }),
      ),
    );
    await act(async () => {
      await putPipelineConfig("/tmp/ep.json", {
        config: {
          mix: { music_under_vo_db: -12 },
          tighten: { max_pause_sec: 2.0 },
        },
      });
    });
    expect(duckingReplanCount()).toBe(countBeforeTighten + 1);
    expect(result.current).toEqual({ kind: "checking" });
    await settle();
    expect(previewDucking).toHaveBeenCalledTimes(2);
    expect(result.current).toEqual({
      kind: "ready",
      plan: plan(true, 0, "p2"),
    });

    // Resetting pipeline config triggers a replan.
    vi.mocked(apiFetch).mockResolvedValueOnce(Response.json(initialCfg));
    await act(async () => {
      await putPipelineConfig("/tmp/ep.json", { reset: true });
    });
    expect(duckingReplanCount()).toBe(countBeforeTighten + 2);
    await settle();
    expect(previewDucking).toHaveBeenCalledTimes(3);
    expect(result.current).toEqual({
      kind: "ready",
      plan: plan(true, 0, "p3"),
    });
  });
});

import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { StatusLive } from "../stage/frame/StatusLive";
import { useDawStore } from "../state/dawStore";
import { DawProvider } from "../state/store";
import {
  resetFeedbackRepeatForTests,
  uiProjectInitial,
} from "../state/uiSlice";
import { minimalProject, pipelineJobSnapshot } from "../test/fixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import {
  MIX_END_SETTLE_MS,
  MIX_START_SETTLE_MS,
} from "./useMixUpdateAnnouncement";

const store = () => useDawStore.getState();

function mixJob(
  overrides: Partial<PipelineJobSnapshot> = {},
): PipelineJobSnapshot {
  return pipelineJobSnapshot({
    id: "rp1",
    kind: "render_preview",
    status: "running",
    message: "Rendering preview",
    ...overrides,
  });
}

function setJob(job: PipelineJobSnapshot | null) {
  act(() => useDawStore.setState({ activityJob: job }));
}

function advance(ms: number) {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

let spoken: string[] = [];
let unsubscribe: () => void;

beforeEach(() => {
  vi.useFakeTimers();
  resetFeedbackRepeatForTests();
  useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
  useDawStore.setState({
    ...uiProjectInitial(),
    pipelineJob: null,
    activityJob: null,
    activityRunningCount: 0,
    jobFeedback: new Map(),
    spokenJobResultIds: [],
    statusAnnouncement: "",
  });
  spoken = [];
  unsubscribe = useDawStore.subscribe((s, prev) => {
    if (s.statusAnnouncementSeq !== prev.statusAnnouncementSeq) {
      spoken.push(s.statusAnnouncement);
    }
  });
  render(
    <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
      <StatusLive />
    </DawProvider>,
  );
});

afterEach(() => {
  unsubscribe();
  vi.useRealTimers();
});

describe("useMixUpdateAnnouncement", () => {
  it("says nothing for a rebuild that ends before the start settle", () => {
    setJob(mixJob());
    advance(100);
    setJob(mixJob({ message: "Assembled timeline" }));
    advance(100);
    setJob(mixJob({ message: "Mixed music" }));
    advance(100);
    setJob(mixJob({ message: "Reconciling transcript" }));
    advance(100);
    setJob(mixJob({ status: "ok", message: "Done" }));
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS + 1000);
    expect(spoken).toEqual([]);
  });

  it("speaks start and end once each for a slow rebuild, the end after it settles", () => {
    setJob(mixJob());
    advance(MIX_START_SETTLE_MS - 1);
    expect(spoken).toEqual([]);
    advance(1);
    expect(spoken).toEqual(["Updating the mix"]);
    setJob(mixJob({ message: "Mixed music" }));
    advance(500);
    setJob(mixJob({ status: "ok", message: "Done" }));
    advance(MIX_END_SETTLE_MS - 1);
    expect(spoken).toEqual(["Updating the mix"]);
    advance(1);
    expect(spoken).toEqual(["Updating the mix", "Mix ready"]);
    advance(10_000);
    expect(spoken).toHaveLength(2);
  });

  it("does not speak the start or end in the toast", () => {
    setJob(mixJob());
    advance(MIX_START_SETTLE_MS);
    expect(store().feedbackToast).toBeNull();
  });

  it("merges a burst of rebuilds into one start and one end", () => {
    setJob(mixJob({ id: "rp1" }));
    advance(MIX_START_SETTLE_MS);
    setJob(mixJob({ id: "rp1", status: "ok" }));
    advance(500);
    setJob(mixJob({ id: "rp2" }));
    advance(1000);
    setJob(mixJob({ id: "rp2", status: "ok" }));
    advance(MIX_END_SETTLE_MS);
    expect(spoken).toEqual(["Updating the mix", "Mix ready"]);
  });

  it("speaks a foreign failure at once in plain words", () => {
    setJob(
      mixJob({
        id: "rp9",
        status: "error",
        message: "ffmpeg exited with PODCAST_MCP_FFMPEG unset",
      }),
    );
    expect(spoken).toHaveLength(1);
    expect(spoken[0]).toMatch(/^The mix couldn't update\. /);
    expect(spoken[0]).not.toMatch(/PODCAST_MCP|ffmpeg exited|Activity/);
    expect(store().feedbackToast).toBeNull();
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS);
    expect(spoken).toHaveLength(1);
  });

  it("stays silent for this tab's own failed rebuild, which the refresh command tells", () => {
    act(() => store().setRenderPreviewBusy(true));
    setJob(mixJob({ id: "own1" }));
    setJob(mixJob({ id: "own1", status: "error", message: "boom" }));
    act(() => {
      store().announceStatus("Refresh failed: boom", { tone: "error" });
      store().setRenderPreviewBusy(false);
    });
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS);
    expect(spoken).toEqual(["Refresh failed: boom"]);
  });

  it("says nothing for a manual Refresh mix", () => {
    act(() => store().setRenderPreviewBusy(true, true));
    setJob(mixJob({ id: "m1" }));
    advance(MIX_START_SETTLE_MS + 500);
    setJob(mixJob({ id: "m1", status: "ok" }));
    act(() => store().setRenderPreviewBusy(false));
    advance(MIX_END_SETTLE_MS + 500);
    expect(spoken).toEqual([]);
  });

  it("says nothing across a project switch", () => {
    setJob(mixJob());
    advance(MIX_START_SETTLE_MS);
    expect(spoken).toEqual(["Updating the mix"]);
    act(() => store().hydrate("/tmp/other.json", minimalProject()));
    setJob(null);
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS + 1000);
    expect(spoken).toEqual(["Updating the mix"]);
  });

  it("says the update stopped when the last rebuild was cancelled", () => {
    setJob(mixJob());
    advance(MIX_START_SETTLE_MS);
    setJob(mixJob({ status: "cancelled" }));
    advance(MIX_END_SETTLE_MS);
    expect(spoken).toEqual(["Updating the mix", "Mix update stopped"]);
  });

  it("says Mix ready again for a second, separate session", () => {
    for (const id of ["a", "b"]) {
      setJob(mixJob({ id }));
      advance(MIX_START_SETTLE_MS);
      setJob(mixJob({ id, status: "ok" }));
      advance(MIX_END_SETTLE_MS);
    }
    expect(spoken).toEqual([
      "Updating the mix",
      "Mix ready",
      "Updating the mix",
      "Mix ready",
    ]);
  });
});

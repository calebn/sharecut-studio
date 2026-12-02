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

function mount() {
  return render(
    <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
      <StatusLive />
    </DawProvider>,
  );
}

const SERVER_FAILURE = "Render preview failed (premix missing)";

let spoken: string[] = [];
let unsubscribe: () => void;
let view: ReturnType<typeof mount>;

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
  view = mount();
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

  it("does not toast the start or the end line", () => {
    setJob(mixJob());
    advance(MIX_START_SETTLE_MS);
    expect(store().feedbackToast).toBeNull();
    setJob(mixJob({ status: "ok" }));
    advance(MIX_END_SETTLE_MS);
    expect(spoken).toEqual(["Updating the mix", "Mix ready"]);
    expect(store().feedbackToast).toBeNull();
  });

  it("measures the start settle from the running rebuild, not from the burst", () => {
    setJob(mixJob({ id: "a" }));
    advance(300);
    setJob(mixJob({ id: "a", status: "ok" }));
    advance(MIX_START_SETTLE_MS - 400);
    setJob(mixJob({ id: "b" }));
    advance(300);
    setJob(mixJob({ id: "b", status: "ok" }));
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS + 1000);
    expect(spoken).toEqual([]);
  });

  it("restarts the start settle when another rebuild takes over a running one", () => {
    setJob(mixJob({ id: "a" }));
    advance(MIX_START_SETTLE_MS - 500);
    setJob(mixJob({ id: "b" }));
    advance(MIX_START_SETTLE_MS - 1);
    expect(spoken).toEqual([]);
    advance(1);
    expect(spoken).toEqual(["Updating the mix"]);
  });

  it("speaks the start when a later rebuild in the session runs long", () => {
    setJob(mixJob({ id: "a" }));
    advance(300);
    setJob(mixJob({ id: "a", status: "ok" }));
    advance(1000);
    setJob(mixJob({ id: "b" }));
    advance(MIX_START_SETTLE_MS - 1);
    expect(spoken).toEqual([]);
    advance(1);
    expect(spoken).toEqual(["Updating the mix"]);
    setJob(mixJob({ id: "b", status: "ok" }));
    advance(MIX_END_SETTLE_MS);
    expect(spoken).toEqual(["Updating the mix", "Mix ready"]);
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

  it("speaks a foreign failure at once in plain words, without the server text", () => {
    setJob(mixJob({ id: "rp9", status: "error", message: SERVER_FAILURE }));
    expect(spoken).toEqual(["The mix couldn't update."]);
    expect(store().feedbackToast).toBeNull();
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS);
    expect(spoken).toHaveLength(1);
  });

  it("names a missing model plainly in a foreign failure", () => {
    setJob(
      mixJob({
        id: "rp9",
        status: "error",
        message: "needs Noise reduction (RNNoise); run `podcast bootstrap`",
        error_code: "model_needed",
        error_model: {
          id: "rnnoise",
          model: "rnnoise",
          label: "Noise reduction (RNNoise)",
          purpose: "noise reduction",
          size: "~0.3 MB",
          size_bytes: 297646,
          state: "missing",
        },
      }),
    );
    expect(spoken).toEqual([
      "The mix couldn't update. Noise reduction (RNNoise) is not downloaded.",
    ]);
  });

  it("speaks a failure once per job however often it is delivered", () => {
    setJob(mixJob({ id: "rp9", status: "error", message: SERVER_FAILURE }));
    advance(5000);
    setJob(mixJob({ id: "rp9", status: "error", message: "again" }));
    advance(5000);
    expect(spoken).toEqual(["The mix couldn't update."]);
  });

  it("stays silent for this tab's own failed rebuild, which the refresh command tells", () => {
    act(() => {
      store().setRenderPreviewBusy(true);
      store().setRenderPreviewOwnJobId("own1");
    });
    setJob(mixJob({ id: "own1" }));
    setJob(mixJob({ id: "own1", status: "error", message: "boom" }));
    act(() => {
      store().announceStatus("Refresh failed: boom", { tone: "error" });
      store().setRenderPreviewBusy(false);
    });
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS);
    expect(spoken).toEqual(["Refresh failed: boom"]);
  });

  it("speaks another client's failure that lands while this tab is busy", () => {
    act(() => {
      store().setRenderPreviewBusy(true);
      store().setRenderPreviewOwnJobId("own1");
    });
    setJob(mixJob({ id: "other", status: "error", message: SERVER_FAILURE }));
    expect(spoken).toEqual(["The mix couldn't update."]);
  });

  it("speaks a fresh foreign failure already on the chip at mount", () => {
    view.unmount();
    spoken = [];
    useDawStore.setState({
      activityJob: mixJob({
        id: "early",
        status: "error",
        message: SERVER_FAILURE,
        last_progress_at: Date.now() / 1000 - 2,
      }),
    });
    act(() => {
      view = mount();
    });
    expect(spoken).toEqual(["The mix couldn't update."]);
  });

  it("stays silent for a stale finished failure that arrives with the first status", () => {
    setJob(
      mixJob({
        id: "old",
        status: "error",
        message: SERVER_FAILURE,
        last_progress_at: Date.now() / 1000 - 3600,
      }),
    );
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS);
    expect(spoken).toEqual([]);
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

  it("says nothing across a project switch and starts clean after it", () => {
    setJob(mixJob());
    advance(MIX_START_SETTLE_MS);
    expect(spoken).toEqual(["Updating the mix"]);
    act(() => store().hydrate("/tmp/other.json", minimalProject()));
    setJob(null);
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS + 1000);
    expect(spoken).toEqual(["Updating the mix"]);
    setJob(mixJob({ id: "n1" }));
    advance(300);
    setJob(mixJob({ id: "n1", status: "ok" }));
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS);
    expect(spoken).toEqual(["Updating the mix"]);
  });

  it("ignores a job carried over from the previous project", () => {
    setJob(mixJob({ id: "carry" }));
    act(() => store().hydrate("/tmp/other.json", minimalProject()));
    setJob(mixJob({ id: "carry", status: "error", message: SERVER_FAILURE }));
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS);
    expect(spoken).toEqual([]);
  });

  it("holds the end line while the refresh command is still busy", () => {
    act(() => store().setRenderPreviewBusy(false));
    setJob(mixJob());
    act(() => store().setRenderPreviewBusy(true));
    advance(MIX_START_SETTLE_MS);
    setJob(mixJob({ status: "ok" }));
    advance(MIX_END_SETTLE_MS * 3);
    expect(spoken).toEqual(["Updating the mix"]);
    act(() => store().setRenderPreviewBusy(false));
    advance(MIX_END_SETTLE_MS - 1);
    expect(spoken).toEqual(["Updating the mix"]);
    advance(1);
    expect(spoken).toEqual(["Updating the mix", "Mix ready"]);
  });

  it("closes the session when another job takes the chip, and does not leak into a later burst", () => {
    setJob(mixJob({ id: "r1" }));
    advance(MIX_START_SETTLE_MS);
    setJob(
      pipelineJobSnapshot({ id: "x1", kind: "export", status: "running" }),
    );
    advance(MIX_END_SETTLE_MS);
    expect(
      spoken.filter((line) => /^(Updating the mix|Mix ready)$/.test(line)),
    ).toEqual(["Updating the mix", "Mix ready"]);
    spoken = [];
    advance(120_000);
    setJob(mixJob({ id: "r2" }));
    advance(300);
    setJob(mixJob({ id: "r2", status: "ok" }));
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS);
    expect(spoken).toEqual([]);
  });

  it("closes a silent session when the rebuild finishes under a busy command and another job takes the chip", () => {
    act(() => store().setRenderPreviewBusy(true));
    setJob(mixJob({ id: "r1" }));
    advance(300);
    setJob(mixJob({ id: "r1", status: "ok" }));
    setJob(
      pipelineJobSnapshot({ id: "x1", kind: "export", status: "running" }),
    );
    act(() => store().setRenderPreviewBusy(false));
    advance(MIX_END_SETTLE_MS + 1000);
    spoken = [];
    advance(120_000);
    setJob(mixJob({ id: "r2" }));
    advance(300);
    setJob(mixJob({ id: "r2", status: "ok" }));
    advance(MIX_START_SETTLE_MS + MIX_END_SETTLE_MS);
    expect(spoken).toEqual([]);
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

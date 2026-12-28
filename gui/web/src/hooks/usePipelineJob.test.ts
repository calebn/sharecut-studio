import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import type {
  PipelineJobSnapshot,
  PipelineStatusResponse,
} from "../types/pipeline";
import {
  applyPipelineJobStatus,
  applyStatus,
  attachTargetId,
  usePipelineJob,
} from "./usePipelineJob";

const loadPipelineStatus = vi.fn();
const pipelineEventsUrl = vi.fn((id?: string | null) =>
  id ? `/api/pipeline/events?job_id=${id}` : "/api/pipeline/events",
);

vi.mock("../api", async () => ({
  openJobStream: (await import("../api/jobStream")).openJobStream,
  loadPipelineStatus: (...args: unknown[]) => loadPipelineStatus(...args),
  pipelineEventsUrl: (...args: unknown[]) =>
    pipelineEventsUrl(...(args as [string | null | undefined])),
}));

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  url: string;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  close = vi.fn(() => {
    this.closed = true;
  });
  closed = false;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  emit(data: unknown) {
    // Like a real EventSource, a closed stream dispatches nothing.
    if (this.closed) {
      return;
    }
    this.onmessage?.({ data: JSON.stringify(data) } as MessageEvent);
  }
}

function job(
  overrides: Partial<PipelineJobSnapshot> = {},
): PipelineJobSnapshot {
  return {
    id: "pipe-1",
    project_path: "/tmp/p.json",
    from_step: null,
    only_step: null,
    kind: "pipeline",
    status: "running",
    current: 1,
    total: 4,
    message: "Aligning",
    error: null,
    elapsed_sec: 1,
    steps: [],
    ...overrides,
  };
}

function agent(
  overrides: Partial<PipelineJobSnapshot> = {},
): PipelineJobSnapshot {
  return job({
    id: "agent-1",
    kind: "agent",
    label: "align_tracks",
    tool_id: "align_tracks",
    message: "Scoring bleed windows",
    current: null,
    total: null,
    ...overrides,
  });
}

describe("usePipelineJob", () => {
  beforeEach(() => {
    FakeEventSource.instances = [];
    vi.stubGlobal("EventSource", FakeEventSource);
    loadPipelineStatus.mockReset();
    pipelineEventsUrl.mockClear();
  });

  afterEach(() => {
    vi.clearAllMocks();
    vi.unstubAllGlobals();
  });

  it("does not fetch status when disabled", async () => {
    renderHook(() => usePipelineJob(null, vi.fn(), { enabled: false }));
    await waitFor(() => {
      expect(loadPipelineStatus).not.toHaveBeenCalled();
    });
  });

  it("bootstraps status when enabled", async () => {
    loadPipelineStatus.mockResolvedValue({
      running: false,
      job: null,
    } satisfies PipelineStatusResponse);
    renderHook(() => usePipelineJob(null, vi.fn(), { enabled: true }));
    await waitFor(() => {
      expect(loadPipelineStatus).toHaveBeenCalled();
    });
  });

  it("publishes setup waiting changes even when the job status is unchanged", async () => {
    vi.useFakeTimers();
    const setSetupWaitingProject = vi.fn();
    const projectPath = "/episodes/queued.sharecut";
    loadPipelineStatus
      .mockResolvedValueOnce({
        running: false,
        job: null,
        waiting_for_setup: true,
      })
      .mockResolvedValue({
        running: false,
        job: null,
        waiting_for_setup: false,
      });
    const { unmount } = renderHook(() =>
      usePipelineJob(null, vi.fn(), { projectPath, setSetupWaitingProject }),
    );
    try {
      await act(async () => vi.advanceTimersByTimeAsync(0));
      expect(setSetupWaitingProject).toHaveBeenLastCalledWith(projectPath);
      await act(async () => vi.advanceTimersByTimeAsync(5000));
      expect(setSetupWaitingProject).toHaveBeenLastCalledWith(null);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it.each([
    "video_export",
    "video_collect",
    "video_relink",
    "video_frame",
  ] as const)(
    "keeps a %s in its own field beside a running job",
    async (kind) => {
      const refresh = job({ id: "r1", kind: "render_preview" });
      const video = job({ id: "v1", kind });
      loadPipelineStatus.mockResolvedValue({
        running: true,
        job: refresh,
        jobs: [refresh, video],
        running_count: 2,
      });
      const setActivityJob = vi.fn();
      const setVideoJob = vi.fn();
      renderHook(() =>
        usePipelineJob(null, vi.fn(), { setActivityJob, setVideoJob }),
      );
      await waitFor(() => expect(setVideoJob).toHaveBeenCalledWith(video));
      expect(setActivityJob).toHaveBeenCalledWith(refresh);
      expect(setActivityJob).not.toHaveBeenCalledWith(video);
    },
  );

  it("keeps the last video export that made something, also behind a later job", async () => {
    const project_path = "/ep/episode.sharecut";
    useDawStore.setState({
      projectPath: project_path,
      finishedVideoExport: null,
      finishedClipExport: null,
    });
    const ended = { kind: "video_export", status: "ok", result: {} } as const;
    const made = job({ ...ended, id: "v2", project_path });
    const jobs = [
      job({ id: "s1", kind: "video_sync", project_path }),
      job({ ...ended, id: "v4", project_path, status: "error", result: null }),
      job({ ...ended, id: "v3", project_path: "/other/episode.sharecut" }),
      made,
      job({ ...ended, id: "v1", project_path }),
    ];
    loadPipelineStatus.mockResolvedValue({ running: true, job: jobs[0], jobs });
    renderHook(() => usePipelineJob(null, vi.fn()));
    await waitFor(() =>
      expect(useDawStore.getState().finishedVideoExport).toBe(made),
    );
  });

  it("keeps the last clips beside the last episode, and no older one from a late list", () => {
    const project_path = "/ep/episode.sharecut";
    useDawStore.setState({
      projectPath: project_path,
      finishedVideoExport: null,
      finishedClipExport: null,
    });
    const ended = (id: string, result: object) =>
      job({
        id,
        kind: "video_export",
        project_path,
        status: "ok",
        result: { ...result },
      });
    const { noteVideoExports } = useDawStore.getState();
    const kept = () => {
      const s = useDawStore.getState();
      return [s.finishedVideoExport?.id, s.finishedClipExport?.id];
    };
    const older = [ended("e1", {}), ended("c1", { clip_id: "a" })];
    const clips = ended("c2", { clips: [] });
    const episode = ended("e2", {});
    noteVideoExports([episode, clips, ...older]);
    expect(kept()).toEqual(["e2", "c2"]);

    for (const last of [episode, clips]) {
      noteVideoExports([
        { ...last, status: "running", result: null },
        ...older,
      ]);
      expect(kept()).toEqual(["e2", "c2"]);
    }

    noteVideoExports([ended("e3", {})]);
    expect(kept()).toEqual(["e3", "c2"]);
  });

  it.each([
    ["a primary agent job", agent()],
    ["a video export", job({ id: "v1", kind: "video_export" })],
  ])("keeps a de-bleed in its own field beside %s", async (_name, other) => {
    const debleed = job({ id: "d1", kind: "debleed", item_id: "cmd_1" });
    loadPipelineStatus.mockResolvedValue({
      running: true,
      job: other,
      jobs: [other, debleed],
      running_count: 2,
    });
    const setDebleedJob = vi.fn();
    renderHook(() =>
      usePipelineJob(null, vi.fn(), {
        setActivityJob: vi.fn(),
        setDebleedJob,
      }),
    );
    await waitFor(() => expect(setDebleedJob).toHaveBeenCalledWith(debleed));
    expect(setDebleedJob).not.toHaveBeenCalledWith(other);
  });

  it("splits jobs into pipeline vs activity store fields", () => {
    const setPipelineJob = vi.fn();
    const setActivityJob = vi.fn();
    const setCount = vi.fn();
    const pipe = job();
    const wrap = agent();
    applyStatus(
      {
        running: true,
        job: wrap,
        jobs: [pipe, wrap],
        running_count: 2,
      },
      setPipelineJob,
      setActivityJob,
      setCount,
    );
    expect(setCount).toHaveBeenCalledWith(2);
    expect(setActivityJob).toHaveBeenCalledWith(wrap);
    expect(setPipelineJob).toHaveBeenCalledWith(pipe);
  });

  it("prefers a live pipeline job for SSE attach while an agent is primary", () => {
    const pipe = job();
    const wrap = agent();
    expect(
      attachTargetId({
        running: true,
        job: wrap,
        jobs: [pipe, wrap],
        running_count: 2,
      }),
    ).toBe(pipe.id);
  });

  it("attaches SSE to the pipeline job when both pipeline and agent are live", async () => {
    const pipe = job();
    const wrap = agent();
    loadPipelineStatus.mockResolvedValue({
      running: true,
      job: wrap,
      jobs: [pipe, wrap],
      running_count: 2,
    } satisfies PipelineStatusResponse);
    const setPipelineJob = vi.fn();
    renderHook(() =>
      usePipelineJob(pipe, setPipelineJob, {
        enabled: true,
        activityJob: wrap,
        setActivityJob: vi.fn(),
        setActivityRunningCount: vi.fn(),
      }),
    );
    await waitFor(() => {
      expect(FakeEventSource.instances.length).toBeGreaterThan(0);
    });
    expect(FakeEventSource.instances.at(-1)?.url).toContain("pipe-1");
  });

  it("does not poll status while the job stream is open", async () => {
    vi.useFakeTimers();
    const pipe = job();
    loadPipelineStatus.mockResolvedValue({
      running: true,
      job: pipe,
      jobs: [pipe],
      running_count: 1,
    } satisfies PipelineStatusResponse);
    const { unmount } = renderHook(() =>
      usePipelineJob(pipe, vi.fn(), { enabled: true }),
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(FakeEventSource.instances.length).toBeGreaterThan(0);
      const es = FakeEventSource.instances.at(-1)!;
      // The server sends a keepalive snapshot every second.
      for (let i = 0; i < 4; i += 1) {
        act(() => {
          es.emit({ type: "status", job: pipe });
        });
        await act(async () => {
          await vi.advanceTimersByTimeAsync(1000);
        });
      }
      act(() => {
        es.emit({ type: "status", job: pipe });
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(900);
      });
      expect(loadPipelineStatus).toHaveBeenCalledTimes(1);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
      expect(loadPipelineStatus).toHaveBeenCalledTimes(2);
      expect(es.close).not.toHaveBeenCalled();
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("polls status every second while the stream is down, and stops once a reconnected stream delivers a frame", async () => {
    vi.useFakeTimers();
    const pipe = job();
    loadPipelineStatus.mockResolvedValue({
      running: true,
      job: pipe,
      jobs: [pipe],
      running_count: 1,
    } satisfies PipelineStatusResponse);
    const { unmount } = renderHook(() =>
      usePipelineJob(pipe, vi.fn(), { enabled: true }),
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const firstEs = FakeEventSource.instances.at(-1)!;
      act(() => {
        firstEs.onerror?.();
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(loadPipelineStatus).toHaveBeenCalledTimes(2);
      expect(firstEs.close).toHaveBeenCalled();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(loadPipelineStatus).toHaveBeenCalledTimes(3);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(FakeEventSource.instances.length).toBe(2);
      const n = loadPipelineStatus.mock.calls.length;

      const secondEs = FakeEventSource.instances.at(-1)!;
      act(() => {
        secondEs.emit({ type: "status", job: pipe });
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2900);
      });
      expect(loadPipelineStatus).toHaveBeenCalledTimes(n);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("treats a stream that stays open but goes silent as down: polls and reconnects", async () => {
    vi.useFakeTimers();
    const pipe = job();
    loadPipelineStatus.mockResolvedValue({
      running: true,
      job: pipe,
      jobs: [pipe],
      running_count: 1,
    } satisfies PipelineStatusResponse);
    const { unmount } = renderHook(() =>
      usePipelineJob(pipe, vi.fn(), { enabled: true }),
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const silentEs = FakeEventSource.instances.at(-1)!;
      act(() => {
        silentEs.emit({ type: "status", job: pipe });
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(4999);
      });
      expect(silentEs.close).not.toHaveBeenCalled();
      expect(loadPipelineStatus).toHaveBeenCalledTimes(1);

      // 5s without a frame: close, one status re-check, 1s poll, reconnect.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(silentEs.close).toHaveBeenCalled();
      expect(loadPipelineStatus).toHaveBeenCalledTimes(3); // re-check + discover
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(loadPipelineStatus).toHaveBeenCalledTimes(4);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(FakeEventSource.instances.length).toBe(2);
      expect(FakeEventSource.instances.at(-1)?.url).toContain("pipe-1");
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("ignores an error from a stream that was already replaced", async () => {
    vi.useFakeTimers();
    const pipe = job();
    loadPipelineStatus.mockResolvedValue({
      running: true,
      job: pipe,
      jobs: [pipe],
      running_count: 1,
    } satisfies PipelineStatusResponse);
    const { unmount } = renderHook(() =>
      usePipelineJob(pipe, vi.fn(), { enabled: true }),
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const firstEs = FakeEventSource.instances.at(-1)!;
      act(() => {
        firstEs.onerror?.();
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      const secondEs = FakeEventSource.instances.at(-1)!;
      expect(secondEs).not.toBe(firstEs);
      act(() => {
        secondEs.emit({ type: "status", job: pipe });
      });
      const n = loadPipelineStatus.mock.calls.length;

      act(() => {
        firstEs.onerror?.();
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(secondEs.close).not.toHaveBeenCalled();
      expect(loadPipelineStatus).toHaveBeenCalledTimes(n);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("cancels the pending reconnect when the down poll sees nothing running", async () => {
    vi.useFakeTimers();
    const pipe = job();
    const running = {
      running: true,
      job: pipe,
      jobs: [pipe],
      running_count: 1,
    } satisfies PipelineStatusResponse;
    loadPipelineStatus
      .mockResolvedValueOnce(running) // bootstrap
      .mockResolvedValueOnce(running) // onerror re-check arms the 2s reconnect
      .mockResolvedValue({
        running: false,
        job: job({ status: "ok" }),
        jobs: [job({ status: "ok" })],
        running_count: 0,
      } satisfies PipelineStatusResponse);
    const { unmount } = renderHook(() =>
      usePipelineJob(pipe, vi.fn(), { enabled: true }),
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      act(() => {
        FakeEventSource.instances.at(-1)!.onerror?.();
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000); // down poll: not running
      });
      const n = loadPipelineStatus.mock.calls.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(FakeEventSource.instances.length).toBe(1);
      expect(loadPipelineStatus).toHaveBeenCalledTimes(n);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("drops a down-poll result that resolves after a stream reattached", async () => {
    vi.useFakeTimers();
    const pipe = job();
    const running = {
      running: true,
      job: pipe,
      jobs: [pipe],
      running_count: 1,
    } satisfies PipelineStatusResponse;
    let resolveLate: (st: PipelineStatusResponse) => void = () => {};
    loadPipelineStatus
      .mockResolvedValueOnce(running) // bootstrap
      .mockResolvedValueOnce(running) // onerror re-check arms the 2s reconnect
      .mockResolvedValueOnce(running) // 1s down poll
      .mockImplementationOnce(
        () =>
          new Promise<PipelineStatusResponse>((resolve) => {
            resolveLate = resolve;
          }),
      ) // 2s down poll: still in flight when the stream reattaches
      .mockResolvedValue(running);
    const setPipelineJob = vi.fn();
    const { unmount } = renderHook(() =>
      usePipelineJob(pipe, setPipelineJob, { enabled: true }),
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      act(() => {
        FakeEventSource.instances.at(-1)!.onerror?.();
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      const reattached = FakeEventSource.instances.at(-1)!;
      expect(FakeEventSource.instances.length).toBe(2);
      setPipelineJob.mockClear();
      await act(async () => {
        resolveLate({ running: false, job: null, jobs: [], running_count: 0 });
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(reattached.close).not.toHaveBeenCalled();
      expect(setPipelineJob).not.toHaveBeenCalled();
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("drops a stream-down re-check that resolves after another job's stream attached", async () => {
    vi.useFakeTimers();
    const pipeA = job();
    const pipeB = job({ id: "pipe-2" });
    const runningA = {
      running: true,
      job: pipeA,
      jobs: [pipeA],
      running_count: 1,
    } satisfies PipelineStatusResponse;
    let resolveLate: (st: PipelineStatusResponse) => void = () => {};
    loadPipelineStatus
      .mockResolvedValueOnce(runningA) // bootstrap
      .mockImplementationOnce(
        () =>
          new Promise<PipelineStatusResponse>((resolve) => {
            resolveLate = resolve;
          }),
      ) // onerror re-check: still in flight when job B's stream attaches
      .mockResolvedValue(runningA);
    const setPipelineJob = vi.fn();
    const { rerender, unmount } = renderHook(
      ({ p }: { p: PipelineJobSnapshot }) =>
        usePipelineJob(p, setPipelineJob, { enabled: true }),
      { initialProps: { p: pipeA } },
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const streamA = FakeEventSource.instances.at(-1)!;
      act(() => {
        streamA.onerror?.();
      });
      rerender({ p: pipeB });
      const streamB = FakeEventSource.instances.at(-1)!;
      expect(streamB.url).toContain("pipe-2");
      act(() => {
        streamB.emit({ type: "status", job: pipeB });
      });
      setPipelineJob.mockClear();
      await act(async () => {
        resolveLate(runningA);
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(streamB.close).not.toHaveBeenCalled();
      expect(FakeEventSource.instances.length).toBe(2);
      expect(setPipelineJob).not.toHaveBeenCalled();
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("drops a post-done refetch that resolves after another job's stream attached", async () => {
    vi.useFakeTimers();
    const pipeA = job();
    const pipeB = job({ id: "pipe-2" });
    const runningA = {
      running: true,
      job: pipeA,
      jobs: [pipeA],
      running_count: 1,
    } satisfies PipelineStatusResponse;
    let resolveLate: (st: PipelineStatusResponse) => void = () => {};
    loadPipelineStatus
      .mockResolvedValueOnce(runningA) // bootstrap
      .mockImplementationOnce(
        () =>
          new Promise<PipelineStatusResponse>((resolve) => {
            resolveLate = resolve;
          }),
      ) // post-done refetch: still in flight when job B's stream attaches
      .mockResolvedValue(runningA);
    const setPipelineJob = vi.fn();
    const { rerender, unmount } = renderHook(
      ({ p }: { p: PipelineJobSnapshot }) =>
        usePipelineJob(p, setPipelineJob, { enabled: true }),
      { initialProps: { p: pipeA } },
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const streamA = FakeEventSource.instances.at(-1)!;
      act(() => {
        streamA.emit({ type: "done", job: job({ status: "ok" }) });
      });
      rerender({ p: pipeB });
      const streamB = FakeEventSource.instances.at(-1)!;
      expect(streamB.url).toContain("pipe-2");
      act(() => {
        streamB.emit({ type: "status", job: pipeB });
      });
      setPipelineJob.mockClear();
      await act(async () => {
        resolveLate(runningA);
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(streamB.close).not.toHaveBeenCalled();
      expect(FakeEventSource.instances.length).toBe(2);
      expect(setPipelineJob).not.toHaveBeenCalled();
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("skips the scheduled reconnect when another job's stream attached during the wait", async () => {
    vi.useFakeTimers();
    const pipeA = job();
    const pipeB = job({ id: "pipe-2" });
    loadPipelineStatus.mockResolvedValue({
      running: true,
      job: pipeA,
      jobs: [pipeA],
      running_count: 1,
    } satisfies PipelineStatusResponse);
    const { rerender, unmount } = renderHook(
      ({ p }: { p: PipelineJobSnapshot }) =>
        usePipelineJob(p, vi.fn(), { enabled: true }),
      { initialProps: { p: pipeA } },
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      act(() => {
        FakeEventSource.instances.at(-1)!.onerror?.();
      });
      // Let the onerror re-check resolve so the 2s reconnect to pipe-1 is armed.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      rerender({ p: pipeB });
      const streamB = FakeEventSource.instances.at(-1)!;
      expect(streamB.url).toContain("pipe-2");
      act(() => {
        streamB.emit({ type: "status", job: pipeB });
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(streamB.close).not.toHaveBeenCalled();
      expect(FakeEventSource.instances.length).toBe(2);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("a stream frame does not replace a different live primary activity job", async () => {
    vi.useFakeTimers();
    const pipe = job();
    const wrap = agent();
    loadPipelineStatus.mockResolvedValue({
      running: true,
      job: wrap,
      jobs: [pipe, wrap],
      running_count: 2,
    } satisfies PipelineStatusResponse);
    const setPipelineJob = vi.fn();
    const setActivityJob = vi.fn();
    const { unmount } = renderHook(() =>
      usePipelineJob(pipe, setPipelineJob, {
        enabled: true,
        activityJob: wrap,
        setActivityJob,
        setActivityRunningCount: vi.fn(),
      }),
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const es = FakeEventSource.instances.at(-1)!;
      setPipelineJob.mockClear();
      setActivityJob.mockClear();
      const updated = job({ message: "Rendering" });
      act(() => {
        es.emit({ type: "status", job: updated });
      });
      expect(setActivityJob).not.toHaveBeenCalled();
      expect(setPipelineJob).toHaveBeenCalledWith(updated);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("uses new callbacks and primary activity without replacing the attached stream", async () => {
    const pipe = job();
    const first = vi.fn();
    const next = vi.fn();
    const setActivityJob = vi.fn();
    loadPipelineStatus.mockResolvedValue({
      running: true,
      job: pipe,
      jobs: [pipe],
      running_count: 1,
    });
    const { rerender } = renderHook(
      ({ receive, activity }) =>
        usePipelineJob(pipe, receive, {
          activityJob: activity,
          setActivityJob,
        }),
      { initialProps: { receive: first, activity: pipe } },
    );
    await act(async () => {
      await Promise.resolve();
    });
    const stream = FakeEventSource.instances.at(-1)!;
    rerender({ receive: next, activity: agent() });
    first.mockClear();
    next.mockClear();
    setActivityJob.mockClear();
    const updated = job({ message: "Rendering" });
    act(() => {
      stream.emit({ type: "status", job: updated });
    });
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(stream.closed).toBe(false);
    expect(first).not.toHaveBeenCalled();
    expect(next).toHaveBeenCalledWith(updated);
    expect(setActivityJob).not.toHaveBeenCalled();
  });

  it("a stream frame updates activity when it is the primary job", async () => {
    vi.useFakeTimers();
    const pipe = job();
    loadPipelineStatus.mockResolvedValue({
      running: true,
      job: pipe,
      jobs: [pipe],
      running_count: 1,
    } satisfies PipelineStatusResponse);
    const setActivityJob = vi.fn();
    const { unmount } = renderHook(() =>
      usePipelineJob(pipe, vi.fn(), {
        enabled: true,
        activityJob: pipe,
        setActivityJob,
        setActivityRunningCount: vi.fn(),
      }),
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const es = FakeEventSource.instances.at(-1)!;
      setActivityJob.mockClear();
      const updated = job({ message: "Rendering" });
      act(() => {
        es.emit({ type: "status", job: updated });
      });
      expect(setActivityJob).toHaveBeenCalledWith(updated);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("attaches SSE to a running Analyze job and routes its frames to activity only", async () => {
    vi.useFakeTimers();
    const an = job({
      id: "an-1",
      kind: "analyze",
      label: "Analyze",
      message: "Scanned host (1/2)",
      current: 1,
      total: 2,
    });
    loadPipelineStatus.mockResolvedValue({
      running: true,
      job: an,
      jobs: [an],
      running_count: 1,
    } satisfies PipelineStatusResponse);
    const setPipelineJob = vi.fn();
    const setActivityJob = vi.fn();
    const { unmount } = renderHook(() =>
      usePipelineJob(null, setPipelineJob, {
        enabled: true,
        activityJob: an,
        setActivityJob,
        setActivityRunningCount: vi.fn(),
      }),
    );
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const es = FakeEventSource.instances.at(-1)!;
      expect(es.url).toBe("/api/pipeline/events?job_id=an-1");
      setActivityJob.mockClear();
      setPipelineJob.mockClear();
      const updated = job({
        ...an,
        message: "Scanned guest (2/2)",
        current: 2,
      });
      act(() => {
        es.emit({ type: "status", job: updated });
      });
      expect(setActivityJob).toHaveBeenCalledWith(updated);
      expect(setPipelineJob).not.toHaveBeenCalledWith(updated);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("re-applies status after a stream done while another job is live", async () => {
    const pipe = job();
    const wrap = agent({ status: "ok" });
    loadPipelineStatus
      .mockResolvedValueOnce({
        running: true,
        job: pipe,
        jobs: [pipe, wrap],
        running_count: 1,
      } satisfies PipelineStatusResponse)
      .mockResolvedValue({
        running: true,
        job: pipe,
        jobs: [pipe],
        running_count: 1,
      } satisfies PipelineStatusResponse);
    const setActivityJob = vi.fn();
    const setCount = vi.fn();
    renderHook(() =>
      usePipelineJob(pipe, vi.fn(), {
        enabled: true,
        activityJob: agent(),
        setActivityJob,
        setActivityRunningCount: setCount,
      }),
    );
    await waitFor(() => {
      expect(FakeEventSource.instances.length).toBeGreaterThan(0);
    });
    const es = FakeEventSource.instances.at(-1)!;
    act(() => {
      es.emit({ type: "done", job: wrap });
    });
    await waitFor(() => {
      expect(setCount).toHaveBeenCalledWith(1);
    });
    expect(setActivityJob).toHaveBeenCalledWith(pipe);
  });

  it("aborts in-flight status fetches and skips reconnect after unmount", async () => {
    let abortCount = 0;
    loadPipelineStatus.mockImplementation((init?: { signal?: AbortSignal }) => {
      return new Promise((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          abortCount += 1;
          reject(Object.assign(new Error("aborted"), { name: "AbortError" }));
        });
      });
    });
    const { unmount } = renderHook(() =>
      usePipelineJob(null, vi.fn(), { enabled: true }),
    );
    await waitFor(() => {
      expect(loadPipelineStatus).toHaveBeenCalled();
    });
    unmount();
    expect(abortCount).toBeGreaterThan(0);
    const before = FakeEventSource.instances.length;
    await act(async () => {
      await Promise.resolve();
    });
    expect(FakeEventSource.instances.length).toBe(before);
  });
});

describe("applyPipelineJobStatus", () => {
  it("clears pipelineJob when no pipeline-kind row is present", () => {
    const setPipelineJob = vi.fn();
    const setActivityJob = vi.fn();
    const setCount = vi.fn();
    applyPipelineJobStatus(
      {
        running: true,
        running_count: 1,
        job: job({ id: "b1", kind: "bounce" }),
        jobs: [job({ id: "b1", kind: "bounce" })],
      },
      setPipelineJob,
      setActivityJob,
      setCount,
    );
    expect(setPipelineJob).toHaveBeenCalledWith(null);
    expect(setActivityJob).toHaveBeenCalledWith(
      expect.objectContaining({ id: "b1", kind: "bounce" }),
    );
    expect(setCount).toHaveBeenCalledWith(1);
  });

  it("keeps a live pipeline job even when an agent job is primary", () => {
    const setPipelineJob = vi.fn();
    const pipe = job({ id: "p1", kind: "pipeline" });
    const wrap = job({ id: "a1", kind: "agent" });
    applyPipelineJobStatus(
      {
        running: true,
        running_count: 2,
        job: wrap,
        jobs: [pipe, wrap],
      },
      setPipelineJob,
    );
    expect(setPipelineJob).toHaveBeenCalledWith(pipe);
  });
});

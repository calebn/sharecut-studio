import { act, render, waitFor } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  cancelPipelineRun,
  followJobToOk,
  JobCancelledError,
  JobFailedError,
  listExportedFiles,
  revealExportedFile,
  startBounceJob,
} from "../../api";
import {
  cancelBounce,
  EXPORT_CANCELLING_REASON,
  startBounce,
} from "../../commands/bounceRunnerHandle";
import type { ExecuteResult } from "../../commands/types";
import type { BounceRequest } from "../../edit/exportRange";
import { bounceResultAction } from "../../services/bounceResultAction";
import * as fileAccess from "../../services/hostFileAccess";
import { useDawStore } from "../../state/dawStore";
import { uiProjectInitial } from "../../state/uiSlice";
import { deferred } from "../../test/deferred";
import { EXPORT_PRESETS } from "../../test/exportPresets";
import { minimalProject } from "../../test/fixtures";
import {
  modelStatus,
  registryRows,
  renderWithLanding,
} from "../../test/renderWithModels";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import { ApiError } from "../../utils/apiError";
import { BounceRunnerProvider } from "./bounceRunner";
import { type BounceRun, useBounceRun } from "./bounceRunnerContext";
import {
  type ExportFlow,
  ExportPresetContext,
  type ExportPresetScope,
  Flow,
} from "./exportFlowContext";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  startBounceJob: vi.fn(),
  followJobToOk: vi.fn(),
  cancelPipelineRun: vi.fn(),
  revealExportedFile: vi.fn(),
  listExportedFiles: vi.fn(),
}));

const PATH = "/tmp/ep/episode.sharecut";

const started: PipelineJobSnapshot = {
  id: "b1",
  project_path: PATH,
  from_step: null,
  only_step: null,
  kind: "bounce",
  status: "running",
  current: 1,
  total: 2,
  message: "Bouncing…",
  error: null,
  elapsed_sec: 3,
  steps: [],
};

const finished: PipelineJobSnapshot = {
  ...started,
  status: "ok",
  result: {
    paths: ["/tmp/ep/export/bounces/mix.wav", "/tmp/ep/export/bounces/mix.mp3"],
    file_ids: ["bounces/mix.wav", "bounces/mix.mp3"],
  },
};

const FULL_MIX: BounceRequest = {
  range: null,
  trackIds: null,
  source: "mix",
  formats: ["wav"],
};

let run: BounceRun;
function Probe() {
  run = useBounceRun();
  return null;
}

function ScopedBounce({ children }: { children: React.ReactNode }) {
  const projectPath = useDawStore((s) => s.projectPath);
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  return (
    <ExportPresetContext.Provider
      value={
        projectPath
          ? {
              catalogue: EXPORT_PRESETS,
              projectPath,
              projectEpoch,
            }
          : null
      }
    >
      <BounceRunnerProvider>{children}</BounceRunnerProvider>
    </ExportPresetContext.Provider>
  );
}
const mount = () =>
  render(
    <ScopedBounce>
      <Probe />
    </ScopedBounce>,
  );

function heldFollow() {
  let settle!: {
    ok: (job: PipelineJobSnapshot) => void;
    fail: (e: Error) => void;
  };
  vi.mocked(followJobToOk).mockImplementation(
    (_id, _label, opts) =>
      new Promise((resolve, reject) => {
        settle = { ok: resolve, fail: reject };
        opts?.signal?.addEventListener("abort", () =>
          reject(new DOMException("Aborted", "AbortError")),
        );
      }),
  );
  return () => settle;
}

const toast = () => useDawStore.getState().feedbackToast;

function listFiles(...ids: string[]) {
  vi.mocked(listExportedFiles).mockResolvedValue({
    files: ids.map((id) => ({
      id,
      name: id,
      kind: "video",
      label: "Video",
      bytes: 1,
      current: true,
    })),
    archive: null,
    folder: null,
    lastExportedAt: null,
  });
}

describe("BounceRunnerProvider", () => {
  beforeEach(() => {
    useDawStore.setState({
      ...uiProjectInitial(),
      projectPath: PATH,
      project: minimalProject(),
      stage: "edit",
      guestMode: null,
      activityJob: null,
      pipelineJob: null,
      jobFeedback: new Map(),
      feedbackToast: null,
    });
    vi.mocked(startBounceJob).mockReset().mockResolvedValue(started);
    vi.mocked(followJobToOk).mockReset();
    vi.mocked(cancelPipelineRun).mockReset().mockResolvedValue(started);
    vi.mocked(revealExportedFile).mockReset().mockResolvedValue(undefined);
    vi.mocked(listExportedFiles).mockReset();
    vi.spyOn(fileAccess, "hostFileAccess").mockReturnValue("reveal");
  });

  it("posts the full mix as one WAV request and ends with a Reveal toast", async () => {
    const settle = heldFollow();
    mount();
    await act(async () => {
      expect(await startBounce(FULL_MIX)).toEqual({ status: "ok" });
    });
    await waitFor(() =>
      expect(run).toEqual({ kind: "running", jobId: "b1", cancelling: false }),
    );
    expect(startBounceJob).toHaveBeenCalledWith(PATH, {
      track_ids: null,
      start_s: null,
      end_s: null,
      formats: ["wav"],
    });
    await act(async () => settle().ok(finished));
    expect(run).toEqual({ kind: "idle" });
    expect(useDawStore.getState().jobFeedback.get("b1")).toMatchObject({
      kind: "ready",
      outcome: {
        kind: "verified",
        copy: "Exported the full mix as WAV",
        action: { label: "Reveal" },
      },
    });
  });

  it("reveals the first file when the Reveal action runs", async () => {
    listFiles("bounces/mix.wav", "bounces/mix.mp3");
    const settle = heldFollow();
    mount();
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() => expect(run).toMatchObject({ jobId: "b1" }));
    await act(async () => settle().ok(finished));
    const feedback = useDawStore.getState().jobFeedback.get("b1");
    const action =
      feedback?.kind === "ready" && feedback.outcome.kind === "verified"
        ? feedback.outcome.action
        : undefined;
    await act(async () => action?.run());
    expect(revealExportedFile).toHaveBeenCalledWith(PATH, "bounces/mix.wav");
  });

  it("offers Download in a browser and clicks one ticketed link per file", async () => {
    vi.spyOn(fileAccess, "hostFileAccess").mockReturnValue("download");
    vi.mocked(listExportedFiles).mockResolvedValue({
      files: [
        {
          id: "bounces/mix.wav",
          name: "mix.wav",
          kind: "bounce",
          label: "Unmastered export",
          bytes: 1,
          current: true,
          ticket: "t1",
        },
        {
          id: "bounces/mix.mp3",
          name: "mix.mp3",
          kind: "bounce",
          label: "Unmastered export",
          bytes: 1,
          current: true,
          ticket: "t2",
        },
      ],
      archive: null,
      folder: null,
      lastExportedAt: null,
    });
    const clicked: string[] = [];
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        clicked.push(this.getAttribute("href") ?? "");
      });
    const settle = heldFollow();
    mount();
    await act(
      async () => await startBounce({ ...FULL_MIX, formats: ["wav", "mp3"] }),
    );
    await waitFor(() => expect(run).toMatchObject({ jobId: "b1" }));
    await act(async () => settle().ok(finished));
    const feedback = useDawStore.getState().jobFeedback.get("b1");
    const action =
      feedback?.kind === "ready" && feedback.outcome.kind === "verified"
        ? feedback.outcome.action
        : undefined;
    expect(action?.label).toBe("Download");
    await act(async () => action?.run());
    expect(clicked).toEqual([
      "/api/export/files/bounces/mix.wav?path=%2Ftmp%2Fep%2Fepisode.sharecut&ticket=t1",
      "/api/export/files/bounces/mix.mp3?path=%2Ftmp%2Fep%2Fepisode.sharecut&ticket=t2",
    ]);
    click.mockRestore();
  });

  it("says that a file which is gone can't be downloaded", async () => {
    vi.mocked(listExportedFiles).mockResolvedValue({
      files: [],
      archive: null,
      folder: null,
      lastExportedAt: null,
    });
    const announce = vi.spyOn(useDawStore.getState(), "announceStatus");
    await bounceResultAction(
      "/tmp/ep/episode.sharecut",
      ["episode.mp4"],
      "download",
    )?.run();
    expect(announce).toHaveBeenCalledWith(
      "That export file is gone. Export it again.",
      { tone: "error" },
    );
    announce.mockRestore();
  });

  it.each([
    ["the first file that is still there", ["b.mp4", "c.mp4"], "c.mp4"],
    ["nothing when all are gone", [], null],
  ])("shows %s in its folder", async (_name, there, shown) => {
    listFiles(...there);
    const announce = vi.spyOn(useDawStore.getState(), "announceStatus");
    await bounceResultAction(
      PATH,
      ["a.mp4", "c.mp4", "b.mp4"],
      "reveal",
    )?.run();
    if (shown) {
      expect(revealExportedFile).toHaveBeenCalledExactlyOnceWith(PATH, shown);
      expect(announce).not.toHaveBeenCalled();
    } else {
      expect(revealExportedFile).not.toHaveBeenCalled();
      expect(announce).toHaveBeenCalledWith(
        "That export file is gone. Export it again.",
        { tone: "error" },
      );
    }
    announce.mockRestore();
  });

  it("ignores a second start while one runs, so one request is posted", async () => {
    heldFollow();
    mount();
    await act(async () => await startBounce(FULL_MIX));
    let second;
    await act(async () => {
      second = await startBounce(FULL_MIX);
    });
    expect(second).toEqual({
      status: "disabled",
      reason: "Export is already running",
    });
    await waitFor(() => expect(run).toMatchObject({ jobId: "b1" }));
    expect(startBounceJob).toHaveBeenCalledTimes(1);
  });

  it.each(["export", "pipeline"] as const)(
    "refuses to start while a %s job is live",
    async (kind) => {
      useDawStore.setState({
        activityJob: { ...started, id: "x1", kind },
      });
      mount();
      let result;
      await act(async () => {
        result = await startBounce(FULL_MIX);
      });
      expect(result).toEqual({
        status: "disabled",
        reason: "Another export is running.",
      });
      expect(startBounceJob).not.toHaveBeenCalled();
    },
  );

  describe("export formats still loading", () => {
    type Formats = {
      presets: ExportPresetScope | null;
      flow: Partial<ExportFlow>;
    };
    let setFormats: (next: Formats) => void;
    const reload = vi.fn(() => 1);
    function LateFormats({ children }: { children: React.ReactNode }) {
      const [formats, set] = useState<Formats>({
        presets: null,
        flow: {
          loading: true,
          settingsError: null,
          loadedGeneration: 0,
          reload,
        },
      });
      setFormats = set;
      return (
        <ExportPresetContext.Provider value={formats.presets}>
          <Flow.Provider value={formats.flow as ExportFlow}>
            <BounceRunnerProvider>{children}</BounceRunnerProvider>
          </Flow.Provider>
        </ExportPresetContext.Provider>
      );
    }
    const loaded = (): Formats => ({
      presets: {
        catalogue: EXPORT_PRESETS,
        projectPath: PATH,
        projectEpoch: useDawStore.getState().projectEpoch,
      },
      flow: {
        loading: false,
        settingsError: null,
        loadedGeneration: 1,
        reload,
      },
    });

    it("waits for the formats and then exports, saying it is loading", async () => {
      heldFollow();
      render(
        <LateFormats>
          <Probe />
        </LateFormats>,
      );
      let result: ExecuteResult | undefined;
      await act(async () => {
        void startBounce(FULL_MIX).then((r) => {
          result = r;
        });
      });
      expect(startBounceJob).not.toHaveBeenCalled();
      expect(toast()).toMatchObject({ message: "Loading export formats…" });
      expect(result).toBeUndefined();
      await act(async () => setFormats(loaded()));
      await waitFor(() => expect(startBounceJob).toHaveBeenCalledTimes(1));
      expect(result).toEqual({ status: "ok" });
    });

    it("starts no export and announces nothing when the project changes while waiting", async () => {
      heldFollow();
      render(
        <LateFormats>
          <Probe />
        </LateFormats>,
      );
      let result: ExecuteResult | undefined;
      await act(async () => {
        void startBounce(FULL_MIX).then((r) => {
          result = r;
        });
      });
      expect(toast()).toMatchObject({ message: "Loading export formats…" });
      await act(async () =>
        useDawStore.setState({ projectPath: "/tmp/other.project.json" }),
      );
      await waitFor(() => expect(result).toBeDefined());
      expect(result).toMatchObject({ status: "disabled", told: true });
      expect(startBounceJob).not.toHaveBeenCalled();
      expect(toast()).toBeNull();
    });

    it("says the formats did not load and retries from the toast", async () => {
      heldFollow();
      render(
        <LateFormats>
          <Probe />
        </LateFormats>,
      );
      await act(async () => {
        void startBounce(FULL_MIX);
        setFormats({
          presets: null,
          flow: {
            loading: false,
            settingsError: "network down",
            loadedGeneration: 0,
            reload,
          },
        });
      });
      await waitFor(() =>
        expect(toast()).toMatchObject({
          message: "Export formats did not load. network down",
          tone: "error",
          action: { label: "Retry" },
        }),
      );
      expect(startBounceJob).not.toHaveBeenCalled();
      await act(async () => {
        void toast()!.action!.run();
        setFormats(loaded());
      });
      expect(reload).toHaveBeenCalled();
      await waitFor(() => expect(startBounceJob).toHaveBeenCalledTimes(1));
    });

    it("announces the refusal when the export restarted from toast Retry cannot run", async () => {
      heldFollow();
      render(
        <LateFormats>
          <Probe />
        </LateFormats>,
      );
      await act(async () => {
        void startBounce(FULL_MIX);
        setFormats({
          presets: null,
          flow: {
            loading: false,
            settingsError: "network down",
            loadedGeneration: 0,
            reload,
          },
        });
      });
      await waitFor(() => expect(toast()?.action?.label).toBe("Retry"));
      await act(async () => {
        void toast()!.action!.run();
        useDawStore.setState({
          activityJob: { ...started, id: "x1", kind: "export" },
        });
        setFormats(loaded());
      });
      await waitFor(() =>
        expect(toast()).toMatchObject({
          message: "Another export is running.",
          tone: "error",
        }),
      );
      expect(startBounceJob).not.toHaveBeenCalled();
    });
  });

  it("refuses a guest", async () => {
    useDawStore.setState({ guestMode: "viewer" });
    mount();
    let result;
    await act(async () => {
      result = await startBounce(FULL_MIX);
    });
    expect(result).toEqual({
      status: "disabled",
      reason: "Only the host can export",
    });
  });

  it("will not cancel before the job has an id", async () => {
    vi.mocked(startBounceJob).mockReturnValue(new Promise(() => undefined));
    mount();
    await act(async () => await startBounce(FULL_MIX));
    let result;
    await act(async () => {
      result = await cancelBounce();
    });
    expect(result).toEqual({
      status: "disabled",
      reason: "Export is still starting",
    });
    expect(cancelPipelineRun).not.toHaveBeenCalled();
  });

  it("cancels the running job by id and stages Export cancelled", async () => {
    const settle = heldFollow();
    mount();
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() => expect(run).toMatchObject({ jobId: "b1" }));
    await act(async () => await cancelBounce());
    expect(cancelPipelineRun).toHaveBeenCalledWith("b1");
    expect(run).toMatchObject({ cancelling: true });
    expect(toast()).toMatchObject({
      message: "Cancelling export…",
      action: null,
    });
    await act(async () =>
      settle().fail(
        new JobCancelledError({ ...started, status: "cancelled" }, "stopped"),
      ),
    );
    expect(run).toEqual({ kind: "idle" });
    expect(useDawStore.getState().jobFeedback.get("b1")).toEqual({
      kind: "ready",
      outcome: { kind: "verified", copy: "Export cancelled." },
      surface: "toast",
    });
    expect(toast()?.message).toBe("Cancelling export…");
  });

  it("shows the running export in a toast whose Cancel stops the job", async () => {
    heldFollow();
    mount();
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() =>
      expect(toast()).toMatchObject({
        message: "Exporting the full mix…",
        tone: "status",
        action: { label: "Cancel" },
      }),
    );
    const cancelAction = toast()!.action!;
    await act(async () => await cancelAction.run());
    expect(cancelPipelineRun).toHaveBeenCalledWith("b1");
    expect(toast()).toMatchObject({
      message: "Cancelling export…",
      action: null,
    });
    const shown = toast();
    await act(async () => await cancelAction.run());
    expect(cancelPipelineRun).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      EXPORT_CANCELLING_REASON,
    );
    expect(toast()).toBe(shown);
  });

  it("keeps a toast with Cancel when the cancel request fails", async () => {
    heldFollow();
    vi.mocked(cancelPipelineRun).mockRejectedValue(new Error("offline"));
    mount();
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() => expect(toast()?.action?.label).toBe("Cancel"));
    await act(async () => await toast()!.action!.run());
    expect(run).toMatchObject({ jobId: "b1", cancelling: false });
    expect(toast()).toMatchObject({
      message: "Couldn't cancel the export. offline",
      tone: "error",
      action: { label: "Cancel" },
    });
  });

  it("stages a plain failure when the job fails after it started", async () => {
    const settle = heldFollow();
    mount();
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() =>
      expect(toast()?.message).toBe("Exporting the full mix…"),
    );
    const error = "Command '[ffmpeg…]' returned non-zero exit status 1.";
    await act(async () =>
      settle().fail(
        new JobFailedError({ ...started, status: "error", error }, error),
      ),
    );
    expect(run).toEqual({ kind: "idle" });
    const feedback = useDawStore.getState().jobFeedback.get("b1");
    expect(feedback).toMatchObject({
      kind: "ready",
      outcome: {
        kind: "failure",
        copy: "Couldn't export the full mix. Try Export again.",
      },
      surface: "toast",
    });
    expect(JSON.stringify(feedback)).not.toContain("Command");
    expect(toast()?.message).toBe("Exporting the full mix…");
  });

  it("says it lost track of the export when the connection drops", async () => {
    const settle = heldFollow();
    mount();
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() => expect(toast()?.action?.label).toBe("Cancel"));
    await act(async () =>
      settle().fail(new Error("Lost connection while waiting for job")),
    );
    expect(toast()).toMatchObject({
      message: "Lost track of the export. It may still finish; check Deliver.",
      tone: "status",
      action: null,
    });
    expect(useDawStore.getState().jobFeedback.get("b1")).toEqual({
      kind: "unverified",
    });
  });

  it("keeps the files a cancel arrived too late to stop", async () => {
    const settle = heldFollow();
    mount();
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() => expect(run).toMatchObject({ jobId: "b1" }));
    await act(async () =>
      settle().fail(
        new JobCancelledError({ ...finished, status: "cancelled" }, "stopped"),
      ),
    );
    expect(useDawStore.getState().jobFeedback.get("b1")).toMatchObject({
      outcome: {
        kind: "verified",
        copy: "Cancel came too late. Exported the full mix as WAV",
      },
    });
  });

  it("tells the person when the server refuses the start", async () => {
    vi.mocked(startBounceJob).mockRejectedValue(new Error("a job is running"));
    mount();
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() => expect(run).toEqual({ kind: "idle" }));
    expect(toast()).toMatchObject({
      message: "Export failed. a job is running",
      tone: "error",
    });
  });

  it("drops the run and announces nothing when the project changes", async () => {
    let finish!: (job: PipelineJobSnapshot) => void;
    vi.mocked(followJobToOk).mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    mount();
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() => expect(run).toMatchObject({ jobId: "b1" }));
    act(() => useDawStore.setState({ projectPath: "/tmp/other.project.json" }));
    await waitFor(() => expect(run).toEqual({ kind: "idle" }));
    await act(async () => finish(finished));
    expect(run).toEqual({ kind: "idle" });
    expect(toast()).toBeNull();
  });

  it("cancels the running job when the project changes", async () => {
    heldFollow();
    mount();
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() => expect(run).toMatchObject({ jobId: "b1" }));
    act(() => useDawStore.setState({ projectPath: "/tmp/other.project.json" }));
    await waitFor(() => expect(cancelPipelineRun).toHaveBeenCalledWith("b1"));
  });

  it("cancels a job whose start resolves after the project changed", async () => {
    const pending = deferred<PipelineJobSnapshot>();
    vi.mocked(startBounceJob).mockReturnValue(pending.promise);
    heldFollow();
    mount();
    await act(async () => await startBounce(FULL_MIX));
    act(() => useDawStore.setState({ projectPath: "/tmp/other.project.json" }));
    expect(cancelPipelineRun).not.toHaveBeenCalled();
    await act(async () => pending.resolve(started));
    await waitFor(() => expect(cancelPipelineRun).toHaveBeenCalledWith("b1"));
  });

  it("keeps the new run after an old one completes in a reopened project", async () => {
    const old = deferred<PipelineJobSnapshot>();
    const next = deferred<PipelineJobSnapshot>();
    vi.mocked(followJobToOk).mockReturnValueOnce(old.promise);
    mount();
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() => expect(run).toMatchObject({ jobId: "b1" }));
    act(() => {
      useDawStore.getState().hydrate("/tmp/other.sharecut", minimalProject());
      useDawStore.getState().hydrate(PATH, minimalProject());
    });
    expect(run).toEqual({ kind: "idle" });
    useDawStore.setState({ activityJob: null });
    vi.mocked(startBounceJob).mockResolvedValue({ ...started, id: "b2" });
    vi.mocked(followJobToOk).mockReturnValueOnce(next.promise);
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() => expect(run).toMatchObject({ jobId: "b2" }));
    await act(async () => old.resolve(finished));
    expect(run).toMatchObject({ kind: "running", jobId: "b2" });
    await act(async () => next.resolve({ ...finished, id: "b2" }));
    expect(run).toEqual({ kind: "idle" });
  });

  describe("model need", () => {
    const needed = () =>
      new ApiError("needs RNNoise", "model_needed", 409, {
        id: "rnnoise",
        variant: null,
        label: "Noise reduction (RNNoise)",
        purpose: "noise reduction",
        size: "~0.3 MB",
        sizeBytes: null,
        state: "missing",
      });
    const mountNeeding = () =>
      renderWithLanding(
        <ScopedBounce>
          <Probe />
        </ScopedBounce>,
        { status: modelStatus(registryRows()) },
      );

    it("toasts a Get action, then exports again on the Edit stage when the model lands", async () => {
      vi.mocked(followJobToOk)
        .mockRejectedValueOnce(needed())
        .mockResolvedValue(finished);
      const { land, api } = mountNeeding();
      await act(async () => await startBounce(FULL_MIX));
      await waitFor(() =>
        expect(toast()).toMatchObject({
          message: "Noise reduction (RNNoise) is not downloaded.",
          tone: "error",
          action: { label: "Get" },
        }),
      );
      expect(startBounceJob).toHaveBeenCalledTimes(1);
      expect(useDawStore.getState().stage).toBe("edit");

      await act(async () => toast()?.action?.run());
      expect(api.download).toHaveBeenCalledWith(["rnnoise"], undefined);

      land("rnnoise");
      await waitFor(() => expect(startBounceJob).toHaveBeenCalledTimes(2));
      await waitFor(() => expect(run).toEqual({ kind: "idle" }));
    });

    it("asks for the model once, then stops retrying when the retry is refused again", async () => {
      vi.mocked(followJobToOk).mockRejectedValue(needed());
      const { land } = mountNeeding();
      await act(async () => await startBounce(FULL_MIX));
      await waitFor(() => expect(toast()?.action?.label).toBe("Get"));
      land("rnnoise");
      await waitFor(() => expect(startBounceJob).toHaveBeenCalledTimes(2));
      expect(toast()?.message).toBe(
        "Noise reduction (RNNoise) is not downloaded.",
      );
      expect(startBounceJob).toHaveBeenCalledTimes(2);
    });

    it("does not export into a different project when the model lands", async () => {
      vi.mocked(followJobToOk)
        .mockRejectedValueOnce(needed())
        .mockResolvedValue(finished);
      const { land } = mountNeeding();
      await act(async () => await startBounce(FULL_MIX));
      await waitFor(() => expect(toast()?.action?.label).toBe("Get"));
      act(() => {
        useDawStore
          .getState()
          .hydrate("/tmp/other.project.json", minimalProject());
        land("rnnoise");
      });
      await act(async () => undefined);
      expect(startBounceJob).toHaveBeenCalledTimes(1);
    });
  });
});

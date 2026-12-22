import { describe, expect, it, vi } from "vitest";
import type { ExportRequest } from "../../stages/deliver/deliverLogic";
import { EXPORT_PRESETS } from "../../test/exportPresets";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import type { ModelNeeded } from "../../utils/apiError";
import { exportOptionsOf, exportStateOf } from "./deliverExport";
import type { ExportFlow, ExportRun } from "./exportFlowContext";
import { exportSettingsFromConfig as settingsFromConfig } from "./exportSettings";

const exportSettingsFromConfig = (config: Record<string, unknown>) =>
  settingsFromConfig(config, EXPORT_PRESETS);

const SETTINGS = exportSettingsFromConfig({
  export: {
    wav: true,
    formats: [{ ext: "mp3", codec: "libmp3lame", bitrate_kbps: 192 }],
  },
  master: { integrated_lufs: -16, true_peak_db: -1.5 },
});

const REQUEST: ExportRequest = {
  settings: { formats: ["mp3"], loudness: "podcast", part: { mode: "whole" } },
  clips: [],
  chapters: [],
  range: null,
};

const SPEAKER: ModelNeeded = {
  id: "speaker-ecapa",
  variant: null,
  label: "Speaker model",
  purpose: "speaker recognition and split",
  size: "~25 MB",
  sizeBytes: null,
  state: "missing",
};

function flowOf(over: Partial<ExportFlow> = {}): ExportFlow {
  return {
    run: { kind: "idle" },
    job: null,
    settings: SETTINGS,
    settingsError: null,
    settingsStatus: "match",
    loading: false,
    loadedGeneration: 1,
    selected: ["mp3"],
    setSelected: vi.fn(),
    loudness: null,
    setLoudness: vi.fn(),
    needs: null,
    request: REQUEST,
    start: vi.fn(),
    cancel: vi.fn(),
    again: vi.fn(),
    reload: vi.fn(() => 1),
    ...over,
  };
}

const JOB: PipelineJobSnapshot = {
  id: "x1",
  project_path: "/p",
  from_step: null,
  only_step: null,
  kind: "export",
  status: "running",
  current: 1,
  total: 4,
  message: "Encoding MP3",
  error: null,
  elapsed_sec: 75,
  steps: [],
  last_progress_at: 1000,
};

const running = (over: Partial<Extract<ExportRun, { kind: "running" }>> = {}) =>
  ({
    kind: "running",
    jobId: "x1",
    cancelling: false,
    cancelError: null,
    ...over,
  }) as const;

describe("format sizes", () => {
  it("sizes a format from its bitrate, a lossless one like FLAC, and the rest like a default MP3", () => {
    expect(
      exportOptionsOf(flowOf()).formats?.map((o) => [o.id, o.bytesPerSecond]),
    ).toEqual([
      ["mp3", 24_000],
      ["m4a", 16_000],
      ["flac", 97_000],
    ]);
    const plain = exportSettingsFromConfig({
      export: { formats: [{ ext: "ogg" }] },
    });
    expect(
      exportOptionsOf(flowOf({ settings: plain })).formats?.find(
        (o) => o.id === "ogg",
      )?.bytesPerSecond,
    ).toBe(16_000);
  });
});

describe("exportOptionsOf", () => {
  it("offers the project's formats and the loudness sentence", () => {
    const options = exportOptionsOf(flowOf());
    expect(options).toEqual({
      formats: [
        { id: "mp3", label: "MP3 · 192 kbps", bytesPerSecond: 24_000 },
        {
          id: "m4a",
          label: "M4A (AAC) · 128 kbps",
          bytesPerSecond: 16_000,
          guidance: EXPORT_PRESETS.deliver.find((row) => row.key === "m4a")
            ?.guidance,
        },
        {
          id: "flac",
          label: "FLAC · lossless",
          bytesPerSecond: 97_000,
          guidance: EXPORT_PRESETS.deliver.find((row) => row.key === "flac")
            ?.guidance,
        },
      ],
      wavAlwaysWritten: true,
      selected: ["mp3"],
      loading: false,
      settingsError: undefined,
      loudnessNote:
        "Project target preview is −16.0 LUFS, peaks under −1.5 dBTP.",
      loudness: {
        choice: null,
        defaultLufs: -16,
        onChoice: expect.any(Function),
      },
      onExportAgain: undefined,
    });
  });

  it("says loading, then the error, with no formats until the config arrives", () => {
    expect(
      exportOptionsOf(flowOf({ settings: null, loading: true })),
    ).toMatchObject({ formats: [], loading: true, wavAlwaysWritten: false });
    expect(
      exportOptionsOf(flowOf({ settings: null, settingsError: "offline" })),
    ).toMatchObject({ formats: [], loading: false, settingsError: "offline" });
  });

  it("has no sentence when the project sets no target", () => {
    const bare = exportSettingsFromConfig({});
    expect(
      exportOptionsOf(flowOf({ settings: bare })).loudnessNote,
    ).toBeUndefined();
  });

  it("offers Try again only after a failure or a cancel", () => {
    const again = vi.fn();
    const at = (run: ExportRun) =>
      exportOptionsOf(flowOf({ run, again })).onExportAgain;
    expect(at({ kind: "failed", reason: "x" })).toBe(again);
    expect(at({ kind: "cancelled", receipt: null, finishedAt: 0 })).toBe(again);
    expect(at({ kind: "idle" })).toBeUndefined();
    expect(at(running())).toBeUndefined();
  });
});

describe("exportStateOf", () => {
  it("is never before anything runs", () => {
    expect(exportStateOf(flowOf(), 0)).toEqual({ phase: "never" });
  });

  it("starts without a job: no bar, nothing to cancel yet", () => {
    expect(exportStateOf(flowOf({ run: running({ jobId: null }) }), 0)).toEqual(
      {
        phase: "running",
        progress: null,
        detail: "Starting export… · Elapsed 0:00",
        cancelReason:
          "The export is still starting. Cancel once it has started.",
        cancelError: undefined,
      },
    );
  });

  it("reports the job's step, bar, elapsed time and a stall", () => {
    expect(exportStateOf(flowOf({ run: running(), job: JOB }), 1000)).toEqual({
      phase: "running",
      progress: 0.25,
      detail: "Encoding MP3 · 1/4 steps · Elapsed 1:15",
      cancelReason: undefined,
      cancelError: undefined,
    });
    expect(
      exportStateOf(flowOf({ run: running(), job: JOB }), 1100),
    ).toMatchObject({
      detail: "Encoding MP3 · 1/4 steps · Elapsed 1:15 · last update 100s ago",
    });
  });

  it("never counts a step past the total", () => {
    const over = { ...JOB, current: 3, total: 2 };
    expect(
      exportStateOf(flowOf({ run: running(), job: over }), 1000),
    ).toMatchObject({
      progress: 1,
      detail: expect.stringContaining("2/2 steps"),
    });
  });

  it("says it is cancelling, and why Cancel is off", () => {
    expect(
      exportStateOf(
        flowOf({ run: running({ cancelling: true }), job: JOB }),
        1000,
      ),
    ).toMatchObject({
      detail:
        "Cancelling… If the master is still being prepared, the export stops once it is ready. · 1/4 steps · Elapsed 1:15",
      cancelReason: "Already cancelling the export.",
    });
  });

  it("passes on a failed cancel", () => {
    expect(
      exportStateOf(
        flowOf({ run: running({ cancelError: "gone" }), job: JOB }),
        1000,
      ),
    ).toMatchObject({ cancelError: "gone", cancelReason: undefined });
  });

  it("shows the Model need row while the flow waits on a model, whatever the run is", () => {
    expect(
      exportStateOf(
        flowOf({ run: running({ jobId: null }), needs: SPEAKER }),
        0,
      ),
    ).toEqual({ phase: "needs-model", model: SPEAKER });
  });

  it("lists what a finished export wrote, with the request it covers", () => {
    const finishedAt = Date.parse("2026-01-02T15:04:00Z");
    expect(
      exportStateOf(
        flowOf({
          run: {
            kind: "done",
            receipt: {
              kind: "canonical",
              appliedSettings: null,
              paths: ["/p/export/ep.wav", "C:\\p\\export\\ep.MP3"],
              master: {
                measured: { integrated_lufs: -16.1, true_peak_db: -1.6 },
              },
            },
            finishedAt,
          },
        }),
        0,
      ),
    ).toEqual({
      phase: "done",
      settingsStatus: "match",
      when: expect.stringMatching(/^at \d{1,2}:\d{2}[\s\u202f](AM|PM)$/),
      exported: REQUEST,
      summary: "Exported 2 files to export/",
      measured: "Measured −16.1 LUFS, true peak −1.6 dBTP.",
    });
  });

  it("shows no export when a run is done but no request is held", () => {
    expect(
      exportStateOf(
        flowOf({
          request: null,
          run: {
            kind: "done",
            receipt: {
              kind: "canonical",
              appliedSettings: null,
              paths: ["/p/export/ep.wav"],
            },
            finishedAt: 0,
          },
        }),
        0,
      ),
    ).toEqual({ phase: "never" });
  });

  it("names a failure", () => {
    expect(
      exportStateOf(flowOf({ run: { kind: "failed", reason: "no disk" } }), 0),
    ).toEqual({ phase: "failed", cause: "no disk" });
  });

  it("shows a published Part when cancel came too late", () => {
    expect(
      exportStateOf(
        flowOf({
          run: {
            kind: "cancelled",
            receipt: {
              kind: "part",
              name: "Trailer",
              fileIds: ["Trailer.mp3"],
            },
            finishedAt: 0,
          },
        }),
        0,
      ),
    ).toEqual({
      phase: "part-done",
      summary: "Cancel came too late. Exported “Trailer”.",
    });
  });

  it("says a cancel wrote nothing, or came too late", () => {
    expect(
      exportStateOf(
        flowOf({ run: { kind: "cancelled", receipt: null, finishedAt: 0 } }),
        0,
      ),
    ).toEqual({
      phase: "cancelled",
      detail: "Export cancelled. Files from an earlier export are unchanged.",
    });
    expect(
      exportStateOf(
        flowOf({
          run: {
            kind: "cancelled",
            receipt: {
              kind: "canonical",
              appliedSettings: null,
              paths: ["/p/export/ep.mp3"],
            },
            finishedAt: 0,
          },
        }),
        0,
      ),
    ).toEqual({
      phase: "cancelled",
      detail: "Cancel came too late. Exported 1 file to export/",
      when: expect.stringMatching(/^at /),
      exported: REQUEST,
    });
  });
});

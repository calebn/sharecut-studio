import { describe, expect, it } from "vitest";
import type { PipelineJobSnapshot } from "../types/pipeline";
import {
  isPipelineKindJob,
  isPipelineSlotBusy,
  isPipelineSlotJob,
  jobResultPaths,
  pipelineChipOpensPanel,
} from "./pipeline";
import {
  hasDeterminateProgress,
  jobHeadline,
  jobPhaseLine,
  pipelineChromeLabel,
  pipelineKindLabel,
  pipelineProgressPercent,
  pipelineUnitNoun,
  pipelineUnitsLabel,
  STALE_AFTER_S,
  staleUpdateLabel,
  truncateHeadline,
} from "./pipelineProgress";

function job(
  overrides: Partial<PipelineJobSnapshot> = {},
): PipelineJobSnapshot {
  return {
    id: "j1",
    project_path: "/tmp/p.json",
    from_step: null,
    only_step: null,
    status: "running",
    current: null,
    total: null,
    message: null,
    error: null,
    elapsed_sec: 0,
    steps: [],
    ...overrides,
  };
}

describe("pipelineProgress", () => {
  it("treats missing total as indeterminate (no bar, no units)", () => {
    const indeterminate = job({ current: 1, total: null, message: "Aligning" });
    expect(hasDeterminateProgress(indeterminate)).toBe(false);
    expect(pipelineProgressPercent(indeterminate)).toBeNull();
    expect(pipelineUnitsLabel(indeterminate)).toBeNull();
  });

  it("exposes percent and units only when total is real", () => {
    const determinate = job({ current: 1, total: 4 });
    expect(hasDeterminateProgress(determinate)).toBe(true);
    expect(pipelineProgressPercent(determinate)).toBe(25);
    expect(pipelineUnitsLabel(determinate)).toBe("1/4 steps");
    expect(
      pipelineUnitsLabel(determinate, pipelineUnitNoun("video_export")),
    ).toBe("25%");
  });

  it("truncates headlines", () => {
    expect(truncateHeadline("short")).toBe("short");
    expect(truncateHeadline("x".repeat(50))?.endsWith("…")).toBe(true);
  });

  it("labels a failed model job plainly, never with the command its raw text carries", () => {
    const raw =
      "needs Noise reduction (RNNoise) (~0.3 MB); run `podcast bootstrap --component rnnoise`";
    const failed = job({
      status: "error",
      message: raw,
      error: raw,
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
    });
    for (const headlineMax of [undefined, 200]) {
      const label = pipelineChromeLabel(failed, { headlineMax });
      expect(label).toContain("Noise reduction (RNNoise) is not downloaded.");
      expect(label).not.toMatch(/bootstrap|needs Noise/);
    }
  });

  it("builds chrome labels with headline and optional units", () => {
    expect(
      pipelineChromeLabel(
        job({
          status: "running",
          message: "Aligning conversation",
          current: 1,
          total: 2,
        }),
      ),
    ).toBe("Pipeline is running · Aligning conversation · 1/2 steps");
    expect(
      pipelineChromeLabel(
        job({
          status: "running",
          message: "Whisper encode",
          current: null,
          total: null,
        }),
      ),
    ).toBe("Pipeline is running · Whisper encode");
    expect(
      pipelineChromeLabel(
        job({
          kind: "analyze",
          status: "running",
          message: "Scanned host (1/2)",
          current: 1,
          total: 2,
        }),
      ),
    ).toBe("Activity is running · Scanned host (1/2) · 1/2 tracks");
  });

  it("uses tracks for Analyze and steps otherwise", () => {
    expect(pipelineUnitNoun("analyze")).toBe("tracks");
    expect(pipelineUnitNoun("video_relink")).toBe("%");
    expect(pipelineUnitNoun("video_frame")).toBe("shots");
    expect(pipelineUnitNoun("split_speakers")).toBe("windows");
    expect(pipelineUnitNoun("pipeline")).toBe("steps");
    expect(pipelineUnitNoun("bounce")).toBe("steps");
    expect(pipelineUnitNoun(undefined)).toBe("steps");
  });

  it("labels bounce/export/render_preview/analyze as Activity, not Pipeline tab jobs", () => {
    expect(pipelineKindLabel("bounce")).toBe("Activity");
    expect(pipelineKindLabel("export")).toBe("Activity");
    expect(pipelineKindLabel("render_preview")).toBe("Activity");
    expect(pipelineKindLabel("analyze")).toBe("Activity");
    expect(pipelineKindLabel("pipeline")).toBe("Pipeline");
    expect(isPipelineKindJob(job({ kind: "bounce" }))).toBe(false);
    expect(isPipelineKindJob(job({ kind: "export" }))).toBe(false);
    expect(isPipelineKindJob(job({ kind: "render_preview" }))).toBe(false);
    expect(isPipelineSlotJob(job({ kind: "bounce" }))).toBe(true);
    expect(isPipelineSlotJob(job({ kind: "export" }))).toBe(true);
    expect(isPipelineSlotJob(job({ kind: "render_preview" }))).toBe(true);
    expect(isPipelineSlotBusy(job({ kind: "bounce", status: "running" }))).toBe(
      true,
    );
    expect(pipelineChipOpensPanel(job({ kind: "bounce" }))).toBe(true);
    expect(pipelineChipOpensPanel(job({ kind: "agent" }))).toBe(false);
    expect(
      pipelineChromeLabel(
        job({
          kind: "bounce",
          label: "Bounce",
          status: "running",
          message: "Mixing bounce…",
        }),
      ),
    ).toBe("Activity is running · Mixing bounce…");
  });

  it("labels agent jobs as Activity with the tool headline", () => {
    expect(pipelineKindLabel("agent")).toBe("Activity");
    expect(pipelineKindLabel("pipeline")).toBe("Pipeline");
    expect(isPipelineKindJob(job({ kind: "agent" }))).toBe(false);
    expect(isPipelineKindJob(job({ kind: "pipeline" }))).toBe(true);
    expect(isPipelineSlotJob(job({ kind: "agent" }))).toBe(false);
    expect(isPipelineSlotJob(job({ kind: "pipeline" }))).toBe(true);
    expect(pipelineChipOpensPanel(job({ kind: "pipeline" }))).toBe(true);
    expect(
      pipelineChromeLabel(
        job({
          kind: "agent",
          label: "align_tracks",
          tool_id: "align_tracks",
          status: "running",
          message: "Scoring bleed windows",
        }),
      ),
    ).toBe("Activity is running · Scoring bleed windows");
  });

  it("reads artifact paths from a terminal job result", () => {
    expect(
      jobResultPaths(job({ result: { paths: ["/a.wav", "/b.mp3"] } })),
    ).toEqual(["/a.wav", "/b.mp3"]);
    expect(
      jobResultPaths({
        result: { paths: ["/a.wav", 1, "/b.mp3"] },
      } as never),
    ).toEqual(["/a.wav", "/b.mp3"]);
    expect(jobResultPaths(job({ result: null }))).toEqual([]);
  });

  it("omits stale copy until last_progress_at is older than STALE_AFTER_S", () => {
    expect(STALE_AFTER_S).toBe(15);
    expect(staleUpdateLabel(null, 100)).toBeNull();
    expect(staleUpdateLabel(undefined, 100)).toBeNull();
    expect(staleUpdateLabel(100, 115)).toBeNull();
    expect(staleUpdateLabel(100, 115.4)).toBe("last update 15s ago");
    expect(staleUpdateLabel(100, 122)).toBe("last update 22s ago");
  });
});

describe("pipelineChromeLabel on a failure", () => {
  it("replaces the job error's internals with the next step", () => {
    const label = pipelineChromeLabel(
      job({
        status: "error",
        message:
          "Export failed: set PODCAST_MCP_FFMPEG and PODCAST_MCP_FFPROBE.",
      }),
      { headlineMax: 200 },
    );
    expect(label).not.toMatch(/PODCAST/);
    expect(label).toContain("Export failed.");
  });
});

describe("jobHeadline", () => {
  const pipeline = (status: PipelineJobSnapshot["status"]) =>
    ({ kind: "pipeline", status }) as const;
  const headline = (
    base: Pick<PipelineJobSnapshot, "kind" | "status">,
    message: string | null,
    label?: string,
  ) => jobHeadline({ ...base, message, label });

  it("turns Running <step> into the row's activity wording", () => {
    expect(headline(pipeline("running"), "Running transcribe_tracks")).toBe(
      "Transcribing",
    );
    expect(headline(pipeline("running"), "Running align_tracks")).toBe(
      "Lining up tracks",
    );
    expect(headline(pipeline("running"), "Running balance_tracks")).toBe(
      "Cleaning",
    );
    expect(
      headline(pipeline("running"), "Running analyze_fillers_pauses"),
    ).toBe("Finding suggestions");
  });

  it("says nothing for a step with no row", () => {
    for (const id of ["export_deliverables", "master_loudness", "mix_music"]) {
      expect(headline(pipeline("running"), `Running ${id}`)).toBeUndefined();
    }
  });

  it("drops Completed <step>: summary on a running or finished pipeline job", () => {
    const text = "Completed clean_audio: highpass on 2 dialogue tracks";
    expect(headline(pipeline("running"), text)).toBeUndefined();
    expect(headline(pipeline("ok"), text)).toBeUndefined();
  });

  it("drops the no-summary Completed <step> the engine sends for a step without one", () => {
    expect(
      headline(pipeline("running"), "Completed clean_audio"),
    ).toBeUndefined();
    expect(headline(pipeline("ok"), "Completed clean_audio")).toBeUndefined();
    expect(headline(pipeline("running"), "Completed clean_audio extra")).toBe(
      "Completed clean_audio extra",
    );
  });

  it("falls back to the job label when the plain message is empty or missing", () => {
    expect(
      headline(pipeline("running"), "Completed align_tracks: ok", "Prepare"),
    ).toBe("Prepare");
    expect(
      headline(pipeline("running"), "Running export_deliverables", "Prepare"),
    ).toBe("Prepare");
    expect(headline(pipeline("running"), null, "Prepare")).toBe("Prepare");
    expect(
      headline(pipeline("running"), "Running align_tracks", "Prepare"),
    ).toBe("Lining up tracks");
  });

  it("reads the room-tone step as the row its run window sits in", () => {
    expect(
      headline(pipeline("running"), "Running extract_room_tone_beds"),
    ).toBe("Lining up tracks");
  });

  it.each(["extract_room_tone_beds", "fill_gate_holes"])(
    "matches the Prepare row's activity for %s when alignment is skipped",
    (step) => {
      const message = `Running ${step}`;
      const skip_steps = ["align_tracks", "require_align_accept"];
      const running = { kind: "pipeline", status: "running", message } as const;
      expect(jobHeadline({ ...running, skip_steps })).toBe("Cleaning");
      expect(jobHeadline({ ...running, skip_steps: ["align_tracks"] })).toBe(
        "Lining up tracks",
      );
      expect(
        pipelineChromeLabel(job({ status: "running", message, skip_steps })),
      ).toBe("Pipeline is running · Cleaning");
      expect(jobHeadline({ ...running, kind: "bounce", skip_steps })).toBe(
        message,
      );
      expect(jobHeadline({ ...running, status: "error", skip_steps })).toBe(
        message,
      );
      expect(
        jobHeadline({
          ...running,
          message: "Running export_deliverables",
          skip_steps,
        }),
      ).toBeUndefined();
    },
  );

  it.each([
    ["Rendering 1 stems…", "Rendering audio for 1 track"],
    ["Rendering 2 stems…", "Rendering audio for 2 tracks"],
  ])("uses plain track audio wording for %s", (message, expected) => {
    expect(headline(pipeline("running"), message)).toBe(expected);
    expect(pipelineChromeLabel(job({ status: "running", message }))).toBe(
      `Pipeline is running · ${expected}`,
    );
    expect(headline({ kind: "bounce", status: "running" }, message)).toBe(
      message,
    );
    expect(headline(pipeline("ok"), message)).toBe(message);
  });

  it("leaves other render progress wording unchanged", () => {
    expect(headline(pipeline("running"), "Rendering track stems")).toBe(
      "Rendering track stems",
    );
    expect(headline(pipeline("running"), "Rendering 2 stems")).toBe(
      "Rendering 2 stems",
    );
  });

  it("leaves other messages, other kinds and failures unchanged", () => {
    expect(headline(pipeline("running"), "Writing deliverables")).toBe(
      "Writing deliverables",
    );
    expect(headline({ kind: "bounce", status: "running" }, "Running x_y")).toBe(
      "Running x_y",
    );
    expect(headline(pipeline("error"), "Completed clean_audio: boom")).toBe(
      "Completed clean_audio: boom",
    );
    expect(headline(pipeline("running"), null)).toBeUndefined();
  });

  it("feeds the chrome label so the chip never names a step id", () => {
    expect(
      pipelineChromeLabel(
        job({ status: "running", message: "Running export_deliverables" }),
      ),
    ).toBe("Pipeline is running");
    expect(
      pipelineChromeLabel(
        job({ status: "running", message: "Running align_tracks" }),
      ),
    ).toBe("Pipeline is running · Lining up tracks");
    expect(
      pipelineChromeLabel(
        job({
          status: "ok",
          message: "Completed export_deliverables: 2 files",
        }),
      ),
    ).toBe("Pipeline finished");
  });
});

describe("jobPhaseLine", () => {
  it("drops the closing count so only a phase change is new", () => {
    // It is said once for each file, not with every gigabyte.
    expect(jobPhaseLine("Reading ann.mov, 1.2 of 4.5 GB")).toBe(
      "Reading ann.mov",
    );
    // The files of a folder with everyone's cameras.
    expect(jobPhaseLine("Ann, 1 of 2: Copying ann.mov, 12 of 40 GB")).toBe(
      "Ann, 1 of 2: Copying ann.mov",
    );
    expect(jobPhaseLine("Normalizing loudness 53 of 60 s")).toBe(
      "Normalizing loudness",
    );
    expect(jobPhaseLine("Normalizing loudness (pass 2) 5 of 60 s")).toBe(
      "Normalizing loudness (pass 2)",
    );
    expect(jobPhaseLine("Building proxies (3 of 5)")).toBe("Building proxies");
    expect(jobPhaseLine("Rendering chunk 2 of 9")).toBe("Rendering chunk");
  });

  it("drops a closing byte count, so a transfer is spoken once a file", () => {
    expect(jobPhaseLine("Copying 2 of 6 · 1.1 GB of 4.1 GB")).toBe(
      "Copying 2 of 6",
    );
    expect(jobPhaseLine("Checking 1 of 4 · 0.0 KB of 153.8 MB")).toBe(
      "Checking 1 of 4",
    );
    expect(jobPhaseLine("Fetching original 1 of 2: a.wav, 1.0 of 4.0 MB")).toBe(
      "Fetching original 1 of 2: a.wav",
    );
  });

  it("keeps a closing status word and a count inside other words", () => {
    expect(jobPhaseLine("Step 2 of 5 done")).toBe("Step 2 of 5 done");
    expect(jobPhaseLine("Built proxy (Intro 3 of 5)")).toBe(
      "Built proxy (Intro 3 of 5)",
    );
    expect(jobPhaseLine("Checking master loudness 12 of 60 s")).toBe(
      "Checking master loudness",
    );
  });

  it("keeps a line with no closing count, and drops a bare count", () => {
    expect(jobPhaseLine("Writing deliverables…")).toBe("Writing deliverables…");
    expect(jobPhaseLine("Kit entry 2 of 4 (Intro) failed")).toBe(
      "Kit entry 2 of 4 (Intro) failed",
    );
    expect(jobPhaseLine("3 of 5")).toBeUndefined();
    expect(jobPhaseLine(undefined)).toBeUndefined();
  });
});

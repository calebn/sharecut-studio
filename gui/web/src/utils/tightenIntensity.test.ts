import { describe, expect, it } from "vitest";
import { EXPORT_PRESETS } from "../test/exportPresets";
import type {
  PipelineConfigResponse,
  PipelineJobSnapshot,
} from "../types/pipeline";
import {
  currentTightenIntensity,
  findHitsConfirm,
  findHitsRunError,
  findHitsRunGated,
  tightenProposeRunOptions,
} from "./tightenIntensity";

function cfg(config: Record<string, unknown> = {}): PipelineConfigResponse {
  return {
    defaults: {},
    config,
    enabled_steps: [],
    unattended: true,
    steps: [],
    params: [
      {
        path: "tighten.intensity",
        label: "x",
        description: "x",
        type: "enum",
        enum: ["light", "medium", "aggressive"],
        default: "medium",
        group: "common",
        section: "tighten",
        affects: [],
      },
    ],
    components: {},
    step_names: [],
    export_presets: EXPORT_PRESETS,
  };
}

describe("tightenIntensity helpers", () => {
  it("prefers the working set, then the catalog default", () => {
    expect(currentTightenIntensity(null)).toBeNull();
    expect(currentTightenIntensity(cfg())).toBe("medium");
    expect(
      currentTightenIntensity(cfg({ tighten: { intensity: "light" } })),
    ).toBe("light");
  });

  it("builds a one-step run that forces tighten on without mutating input", () => {
    const input = cfg({ tighten: { max_pause_sec: 1.2, enabled: false } });
    const before = structuredClone(input.config);
    const opts = tightenProposeRunOptions(input, "light");
    expect(opts.onlyStep).toBe("analyze_fillers_pauses");
    expect(opts.useWorkingSet).toBe(false);
    expect(opts.config?.tighten).toEqual({
      max_pause_sec: 1.2,
      intensity: "light",
      enabled: true,
    });
    expect(input.config).toEqual(before);
  });
});

describe("findHitsConfirm", () => {
  it("asks only when hits are listed", () => {
    expect(findHitsConfirm(0)).toBeNull();
    expect(findHitsConfirm(3)).toEqual({
      title: "Find more again?",
      message:
        "Tighten analysis runs again and replaces the 3 pending hits in this list, including ones you nudged.",
      keepLabel: "Keep suggestions",
      actionLabel: "Find more",
      danger: true,
    });
    expect(findHitsConfirm(1)?.message).toContain("the 1 pending hit in");
  });
});

describe("findHitsRunError", () => {
  const snap = (
    over: Partial<PipelineJobSnapshot> = {},
  ): PipelineJobSnapshot => ({
    id: "j1",
    project_path: "/p",
    from_step: null,
    only_step: "analyze_fillers_pauses",
    kind: "pipeline",
    status: "error",
    current: null,
    total: null,
    message: null,
    error: "refine required",
    elapsed_sec: 0,
    steps: [],
    ...over,
  });

  it("returns the error of the started job only", () => {
    expect(findHitsRunError("j1", snap())).toBe("refine required");
    expect(findHitsRunError(null, snap())).toBeNull();
    expect(findHitsRunError("other", snap())).toBeNull();
    expect(findHitsRunError("j1", snap({ status: "running" }))).toBeNull();
    expect(findHitsRunError("j1", snap({ error: null }))).toBe(
      "Finding more suggestions failed.",
    );
  });

  it("reads a refused transcript gate plainly", () => {
    const gate = snap({
      error: "Run podcast transcript refine-done",
      error_code: "transcript_refine_required",
    });
    expect(findHitsRunError("j1", gate)).toBe(
      "The transcript isn't checked yet. Check it, then try again.",
    );
  });

  it("flags only this run's failed gate as gated", () => {
    const gate = snap({ error_code: "transcript_refine_required" });
    expect(findHitsRunGated("j1", gate)).toBe(true);
    expect(findHitsRunGated("other", gate)).toBe(false);
    expect(findHitsRunGated(null, gate)).toBe(false);
    expect(findHitsRunGated("j1", { ...gate, status: "running" })).toBe(false);
    expect(findHitsRunGated("j1", snap())).toBe(false);
    expect(findHitsRunGated("j1", null)).toBe(false);
  });
});

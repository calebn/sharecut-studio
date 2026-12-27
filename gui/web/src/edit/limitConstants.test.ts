import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { SRC_ROOT } from "../test/sourceFiles";
import {
  FADER_MAX_DB,
  FADER_MIN_DB,
  JOIN_FADE_LIMIT_MAX_MS,
  JOIN_GAP_TOLERANCE_SEC,
  MAX_KEEPER_SEGMENTS,
  MAX_KEEPER_TAKES,
  MIN_EDGE_SPAN_SEC,
  PLAN_FORMAT,
  PLAN_SEMANTICS_REV,
  RIPPLE_EDGE_EPS_SEC,
  SPLIT_MICRO_FADE_MS,
  TIME_EPS_SEC,
} from "../types/limits.generated";

function constants(name: string): Record<string, number> {
  const text = readFileSync(join(SRC_ROOT, "../../../contracts", name), "utf8");
  return JSON.parse(text).constants;
}

describe("geometry constants match contracts/*.json", () => {
  it("trim edge span and time epsilon", () => {
    const trim = constants("trim-edge-limits.json");
    expect(MIN_EDGE_SPAN_SEC).toBe(trim.min_clip_span_sec);
    expect(TIME_EPS_SEC).toBe(trim.time_eps_sec);
  });

  it("join gap tolerance", () => {
    expect(JOIN_GAP_TOLERANCE_SEC).toBe(
      constants("join-length-limits.json").join_gap_tolerance_sec,
    );
  });

  it("split micro fade", () => {
    expect(SPLIT_MICRO_FADE_MS).toBe(
      constants("join-length-limits.json").split_micro_fade_ms,
    );
  });

  it("ripple edge epsilon", () => {
    expect(RIPPLE_EDGE_EPS_SEC).toBe(
      constants("ripple-scope.json").edge_eps_sec,
    );
  });

  it("render plan format and revision", () => {
    const plan = JSON.parse(
      readFileSync(
        join(SRC_ROOT, "../../../contracts/video-plan.json"),
        "utf8",
      ),
    ).constants;
    expect(PLAN_FORMAT).toBe(plan.plan_format);
    expect(PLAN_SEMANTICS_REV).toBe(plan.plan_semantics_rev);
  });

  it("audio fader bounds", () => {
    const audio = constants("audio-limits.json");
    expect(FADER_MIN_DB).toBe(audio.fader_min_db);
    expect(FADER_MAX_DB).toBe(audio.fader_max_db);
  });

  it("join fade limit max ms", () => {
    expect(JOIN_FADE_LIMIT_MAX_MS).toBe(
      constants("join-length-limits.json").join_fade_limit_max_ms,
    );
  });

  it("keeper take and segment caps", () => {
    const keeper = constants("keeper-limits.json");
    expect(MAX_KEEPER_TAKES).toBe(keeper.max_keeper_takes);
    expect(MAX_KEEPER_SEGMENTS).toBe(keeper.max_keeper_segments);
  });
});

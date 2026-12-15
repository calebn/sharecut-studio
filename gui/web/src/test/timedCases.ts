import { readFileSync } from "node:fs";
import type { ClipRow, FadeCurve } from "../types/project";

type Pair = [number, number | null];

export interface ShellCase {
  name: string;
  clip: {
    id: string;
    track_id: string;
    source_start: number;
    source_end: number;
    timeline_start: number;
    timing?: {
      steps: { at: number; delta_sec: number }[];
      drift_ppm?: number;
    };
  };
  timeline_end: number;
  pieces: [number, number, number][];
  source_to_timeline: Pair[];
  timeline_to_source: Pair[];
  shift_at: [number, number][];
  shells?: {
    fade_in_ms: number;
    fade_out_ms: number;
    micro_fade_ms: number;
    fade_in_curve?: FadeCurve;
    fade_out_curve?: FadeCurve;
    expect: [number, number, number, number, number, string, string, string][];
  };
  holes?: [number, number][];
}

export const CASES: ShellCase[] = JSON.parse(
  readFileSync(
    `${process.cwd()}/../../tests/fixtures/timing_map/cases.json`,
    "utf8",
  ),
).cases;
export const TIMED_CASES = CASES.filter((c) => c.shells);

export function timedRow(c: ShellCase, extra: Partial<ClipRow> = {}): ClipRow {
  const { timing, ...rest } = c.clip;
  const overlay = c.shells;
  return {
    join_in_mode: "fade",
    source_id: null,
    source_duration_sec: null,
    recording_key: null,
    fade_in_ms: overlay?.fade_in_ms ?? 0,
    fade_out_ms: overlay?.fade_out_ms ?? 0,
    fade_in_curve: overlay?.fade_in_curve,
    fade_out_curve: overlay?.fade_out_curve,
    timeline_end: c.timeline_end,
    ...rest,
    ...(timing
      ? {
          timing: {
            method: "x",
            micro_fade_ms: overlay?.micro_fade_ms ?? 10,
            ...timing,
          },
        }
      : {}),
    ...extra,
  } as ClipRow;
}

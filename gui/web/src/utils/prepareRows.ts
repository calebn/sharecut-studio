import type { PipelineStepTiming } from "../types/pipeline";

export type ReadyRowId = "add" | "transcribe" | "align" | "clean" | "suggest";

export const ROW_ORDER: readonly ReadyRowId[] = [
  "add",
  "transcribe",
  "align",
  "clean",
  "suggest",
];

/** The row each pipeline step belongs to (spec INT-PREPARE-RUN). */
export const ROW_STEPS: Readonly<Record<ReadyRowId, readonly string[]>> = {
  add: ["ingest_tracks"],
  transcribe: ["transcribe_tracks"],
  align: [
    "align_tracks",
    "require_align_accept",
    "merge_transcript",
    "render_dialogue_stems",
    "reconcile_transcript",
    "precorrect_transcript",
  ],
  clean: [
    "extract_room_tone_beds",
    "fill_gate_holes",
    "clean_audio",
    "compress_tracks",
    "balance_tracks",
    "assemble_timeline",
  ],
  suggest: ["analyze_fillers_pauses", "apply_sound_actions"],
};

export const ALIGN_PLAN_OPERATIONS = [
  {
    step: "align_tracks",
    label: "Line up tracks",
    plain: "lined up tracks",
  },
  {
    step: "require_align_accept",
    label: "Check alignment",
    plain: "checked the lineup",
  },
] as const;

const RUN_WINDOW_ROW: Readonly<Partial<Record<string, "align">>> = {
  extract_room_tone_beds: "align",
  fill_gate_holes: "align",
};

export function ownerRow(step: string): ReadyRowId | undefined {
  return ROW_ORDER.find((id) => ROW_STEPS[id].includes(step));
}

export function windowRow(
  step: string,
  skipSteps?: readonly string[],
): ReadyRowId | undefined {
  const window = RUN_WINDOW_ROW[step];
  return window !== undefined &&
    !ALIGN_PLAN_OPERATIONS.every((operation) =>
      skipSteps?.includes(operation.step),
    )
    ? window
    : ownerRow(step);
}

export const ROW_ACTIVITY: Readonly<Record<ReadyRowId, string>> = {
  add: "Adding audio",
  transcribe: "Transcribing",
  align: "Lining up tracks",
  clean: "Cleaning",
  suggest: "Finding suggestions",
};

/** What the row a step runs in is doing, for lines that must not name the step. */
export function stepActivity(
  step: string,
  skipSteps?: readonly string[],
): string | undefined {
  const row = windowRow(step, skipSteps);
  return row === undefined || row === "add" ? undefined : ROW_ACTIVITY[row];
}

export function reuseFromSteps(
  steps: readonly PipelineStepTiming[],
): string | undefined {
  let reused = 0;
  let recomputed = 0;
  for (const step of steps) {
    if (!step.reuse) continue;
    reused += step.reuse.reused;
    recomputed += step.reuse.recomputed;
  }
  return reused > 0 ? `${recomputed} new · ${reused} reused` : undefined;
}

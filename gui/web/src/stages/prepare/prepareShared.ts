import type {
  PipelineConfigResponse,
  PipelineJobSnapshot,
} from "../../types/pipeline";
import { getByPath } from "../../utils/configPath";
import {
  ALIGN_PLAN_OPERATIONS,
  ROW_STEPS,
  reuseFromSteps,
} from "../../utils/prepareRows";
import type { ReadyRowId } from "./ReadyList";

export type PlanOperation = {
  step: string;
  label: string;
  plain?: string;
  enabledPath?: string;
  optional?: boolean;
};

export type PlanSettings = Pick<
  PipelineConfigResponse,
  "step_names" | "enabled_steps" | "config"
>;

export const SOUND_OPERATION: PlanOperation = {
  step: "apply_sound_actions",
  label: "Apply sound actions",
  enabledPath: "tighten.apply_non_speech",
};

export const PLAN_OPERATIONS: Readonly<
  Record<ReadyRowId, readonly PlanOperation[]>
> = {
  add: [],
  transcribe: [{ step: "transcribe_tracks", label: "Transcribe" }],
  align: ALIGN_PLAN_OPERATIONS,
  clean: [
    {
      step: "extract_room_tone_beds",
      label: "Room tone bed",
      enabledPath: "room_tone.extract_bed",
      optional: true,
    },
    {
      step: "fill_gate_holes",
      label: "Fill gate holes",
      plain: "filled gaps",
    },
    { step: "clean_audio", label: "Clean", plain: "cleaned" },
    {
      step: "compress_tracks",
      label: "Compress",
      plain: "evened out loudness",
    },
    { step: "balance_tracks", label: "Balance", plain: "levelled" },
  ],
  suggest: [
    {
      step: "analyze_fillers_pauses",
      label: "Find suggestions",
      enabledPath: "tighten.enabled",
    },
  ],
};

export const ROW_TITLE: Record<ReadyRowId, string> = {
  add: "Add audio",
  transcribe: "Transcribe",
  align: "Line up tracks",
  clean: "Clean and level",
  suggest: "Find suggestions",
};

export function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function pathAllows(settings: PlanSettings, operation: PlanOperation) {
  return (
    !operation.enabledPath ||
    getByPath(settings.config, operation.enabledPath) === true
  );
}

export function ownOperations(row: ReadyRowId): readonly PlanOperation[] {
  return row === "suggest"
    ? [...PLAN_OPERATIONS.suggest, SOUND_OPERATION]
    : PLAN_OPERATIONS[row];
}

export function reportsInRow(row: ReadyRowId, step: string): boolean {
  return ROW_STEPS[row].includes(step) && step !== "extract_room_tone_beds";
}

export function reuseDetail(
  job: PipelineJobSnapshot | null,
  row: ReadyRowId,
): string | undefined {
  return reuseFromSteps(
    (job?.steps ?? []).filter((step) => reportsInRow(row, step.name)),
  );
}

export function isLive(job: PipelineJobSnapshot | null): boolean {
  return job?.status === "running" || job?.status === "queued";
}

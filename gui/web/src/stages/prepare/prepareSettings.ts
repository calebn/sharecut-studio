import type { NeedTarget } from "../../models";
import type { StageId } from "../../types/stage";
import { getByPath, setByPath } from "../../utils/configPath";
import { loudnessOf, nearestLoudness } from "../../utils/loudness";
import { ROW_ACTIVITY } from "../../utils/prepareRows";
import type { StoppedRun } from "./agentRun";
import type { CleanupSettings } from "./PrepareView";
import type { PreparePhase } from "./prepareAnnouncement";
import { plural } from "./prepareShared";
import type { ReadyRowData } from "./ReadyList";

export const TIGHTEN_INTENSITY_PATH = "tighten.intensity";
const MASTER_LUFS_PATH = "master.integrated_lufs";

type PhaseInput = {
  sources: number;
  ingestBusy: boolean;
  checking: boolean;
  /** The run is stopped on a missing model. */
  model?: NeedTarget | null;
  waiting?: boolean;
  waitingForSetup?: boolean;
  /** The rows are the plan for audio added after a run. */
  plan?: boolean;
  /** A stopped current run can contain only deliberately omitted rows. */
  stoppedRun?: StoppedRun;
  rows: readonly ReadyRowData[];
};

type PhaseResult = {
  phase: PreparePhase;
  failure?: { step: string; cause: string; retry?: false };
};

export function preparePhase(input: PhaseInput): PhaseResult {
  if (input.sources === 0 && !input.ingestBusy) return { phase: "empty" };
  if (input.ingestBusy) return { phase: "adding" };
  if (input.waitingForSetup) return { phase: "waiting-for-setup" };
  if (input.checking) return { phase: "checking" };
  const failed = input.rows.find((row) => row.state === "failed");
  if (failed) {
    return {
      phase: "failed",
      failure: {
        step: ROW_ACTIVITY[failed.id],
        cause: failed.details ?? failed.detail ?? "It did not finish.",
        ...(failed.action ? {} : { retry: false }),
      },
    };
  }
  // The run was refused, so no work runs while the model asks or downloads.
  if (input.model) {
    return { phase: "needs-model" };
  }
  // Hand fixes would be replaced: the row asks, so the question is spoken.
  if (input.rows.some((row) => row.body?.kind === "keep-fixes")) {
    return { phase: "keep-fixes" };
  }
  // Refused for a busy slot: it starts by itself when the slot frees.
  if (input.waiting) return { phase: "waiting" };
  if (input.plan) return { phase: "new-audio" };
  if (input.stoppedRun) {
    return {
      phase: "failed",
      failure: {
        step: "Processing",
        cause:
          input.stoppedRun.error ??
          (input.stoppedRun.status === "cancelled"
            ? "The run was stopped."
            : "The run did not finish."),
        retry: input.stoppedRun.retry,
      },
    };
  }
  // Never started (a row offers Prepare audio): nothing runs until it is tapped.
  if (input.rows.some((row) => row.state === "queued" && row.action)) {
    return { phase: "not-started" };
  }
  // A row that waits on the person (word timing to download, hand fixes to
  // keep) is not work in progress: nothing runs, so the hand-off is not held.
  if (
    input.rows.length > 0 &&
    input.rows.every(
      (r) =>
        r.state === "done" ||
        r.state === "needs-you" ||
        (r.state === "queued" && r.runDisposition === "omitted"),
    )
  ) {
    return { phase: "done" };
  }
  return { phase: "transcribing" };
}

export function isWorking(phase: PreparePhase): boolean {
  return phase === "adding" || phase === "checking" || phase === "transcribing";
}

export const PROCESS_NEW_AUDIO = "Process new audio";

type PrepareHandoff = {
  label: string;
  target: "review" | "edit" | "process";
};

/** Where Prepare sends the host next: decisions first, then the Edit. */
export function prepareHandoff(input: {
  pendingReviewCount: number;
  /** New audio waits to be processed: the hand-off runs it. */
  newAudio?: boolean;
}): PrepareHandoff {
  if (input.newAudio) {
    return { label: PROCESS_NEW_AUDIO, target: "process" };
  }
  const count = input.pendingReviewCount;
  return count > 0
    ? {
        label: `Review ${plural(count, "suggestion", "suggestions")}`,
        target: "review",
      }
    : { label: "Edit", target: "edit" };
}

export const STILL_GETTING_READY = "Still getting ready";

/** The hand-off: always offered; quiet, with its reason, while work runs. */
export function handoffProps(
  phase: PreparePhase,
  { label, target }: PrepareHandoff,
): { label: string; stage: StageId; disabledReason?: string } {
  const offered = { label, stage: handoffStage(target) };
  return isWorking(phase)
    ? { ...offered, disabledReason: STILL_GETTING_READY }
    : offered;
}

export function handoffStage(target: PrepareHandoff["target"]): StageId {
  return target === "process" ? "prepare" : target;
}

const TIGHT_TO_INTENSITY = {
  light: "light",
  medium: "medium",
  tight: "aggressive",
} as const satisfies Record<CleanupSettings["tight"], string>;

const DEFAULT_CLEANUP: CleanupSettings = {
  tight: "medium",
  loudness: "podcast",
};

export function cleanupFromConfig(
  config: Readonly<Record<string, unknown>> | null | undefined,
): CleanupSettings {
  if (!config) return DEFAULT_CLEANUP;
  const intensity = getByPath(config, TIGHTEN_INTENSITY_PATH);
  const tight =
    intensity === "aggressive"
      ? "tight"
      : intensity === "light"
        ? "light"
        : "medium";
  const lufs = getByPath(config, MASTER_LUFS_PATH);
  const loudness =
    typeof lufs === "number" ? nearestLoudness(lufs) : DEFAULT_CLEANUP.loudness;
  return { tight, loudness };
}

export function applyCleanup(
  config: Record<string, unknown>,
  next: CleanupSettings,
): Record<string, unknown> {
  return setByPath(
    setByPath(config, TIGHTEN_INTENSITY_PATH, TIGHT_TO_INTENSITY[next.tight]),
    MASTER_LUFS_PATH,
    loudnessOf(next.loudness).lufs,
  );
}

export type VocabularyLists = { terms: string[]; guest_names: string[] };

/** The chips the field shows: terms, then guest names that are not already a term. */
export function vocabularyChips(vocabulary: VocabularyLists): string[] {
  return [...new Set([...vocabulary.terms, ...vocabulary.guest_names])];
}

/** The lists to save for the chips: a guest name stays a guest name while its chip stays. */
export function vocabularyFromChips(
  previous: VocabularyLists,
  chips: readonly string[],
): VocabularyLists {
  const guests = new Set(previous.guest_names);
  return {
    guest_names: chips.filter((chip) => guests.has(chip)),
    terms: chips.filter((chip) => !guests.has(chip)),
  };
}

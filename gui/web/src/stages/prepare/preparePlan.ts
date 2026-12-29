import type { StaleTrack } from "../../api";
import type {
  PipelineConfigResponse,
  PipelineJobSnapshot,
  PipelineStepTiming,
} from "../../types/pipeline";
import { reuseFromSteps } from "../../utils/prepareRows";
import {
  ownOperations,
  PLAN_OPERATIONS,
  type PlanOperation,
  type PlanSettings,
  pathAllows,
  plural,
  ROW_TITLE,
} from "./prepareShared";
import type { ReadyRowData, ReadyRowId } from "./ReadyList";
import { type LanguageStatus, recordedLanguageName } from "./useLanguageStatus";
import { languageName } from "./whisperLanguages";

function enabledPlanOperations(
  settings: PlanSettings,
  row: ReadyRowId,
): readonly PlanOperation[] {
  return PLAN_OPERATIONS[row].filter(
    (operation) =>
      settings.enabled_steps.includes(operation.step) &&
      pathAllows(settings, operation),
  );
}

/**
 * The steps to pass as `skip_steps` for one run: what the saved settings leave
 * off, plus what the person skipped on a plan row. The server takes an explicit
 * list over the saved one, so the saved switches have to be in it.
 */
export function oneRunSkipSteps(
  cfg: Pick<PipelineConfigResponse, "step_names" | "enabled_steps">,
  skipped: ReadonlySet<ReadyRowId>,
): string[] {
  const rowSteps = new Set(
    [...skipped].flatMap((row) =>
      ownOperations(row).map((operation) => operation.step),
    ),
  );
  return cfg.step_names.filter(
    (name) => !cfg.enabled_steps.includes(name) || rowSteps.has(name),
  );
}

/** What the next run would do when audio was added after a finished run. */
export type RerunPlan = {
  /** Who is new: speaker names, else track labels. */
  newNames: readonly string[];
  newFileCount: number;
  /** How many of them had words already, and got another file. */
  replaced?: number;
  kept: number;
  restale?: { count: number; language: string };
  handFixes?: { language: string };
  /** Rows the person skipped for this run only. */
  skipped: ReadonlySet<ReadyRowId>;
  settings: PlanSettings | null;
  settingsError?: string | null;
  /** How long sound actions take; set only while they are on. */
  soundScanTime?: string | null;
};

export function languagePlanOf(
  status: LanguageStatus | null,
  sourceIds: ReadonlySet<string>,
  newIds: ReadonlySet<string>,
): { restale: number; language: string; handFixes: string | null } | null {
  if (!status?.language) return null;
  const earlier = (t: StaleTrack) =>
    sourceIds.has(t.track_id) && !newIds.has(t.track_id);
  const editedIds = new Set(status.edited.map((t) => t.track_id));
  const stale = status.stale.filter(earlier);
  const kept = stale.filter((t) => editedIds.has(t.track_id));
  const restale = stale.length - kept.length;
  if (restale === 0 && kept.length === 0) return null;
  return {
    restale,
    language: languageName(status.language),
    handFixes: kept.length > 0 ? recordedLanguageName(kept) : null,
  };
}

function joined(names: readonly string[]): string {
  return names.length === 2 ? `${names[0]} and ${names[1]}` : (names[0] ?? "");
}

function whoIsNew(names: readonly string[]): string {
  return names.length <= 2 ? joined(names) : `${names.length} new tracks`;
}

/** The line under the plan's title. */
export function planNote(plan: RerunPlan): string {
  if (!plan.settings) {
    return plan.settingsError
      ? "Could not load saved steps. Open Advanced to try again."
      : "Loading saved steps…";
  }
  const { newNames: names, kept } = plan;
  const first =
    names.length === 1
      ? `${names[0]}’s audio is new.`
      : `${names.length === 2 ? joined(names) : `${names.length} tracks`} have new audio.`;
  return `${first} ${restOfPlan(kept, plan.restale)}`;
}

function restOfPlan(kept: number, restale: RerunPlan["restale"]): string {
  if (!restale || restale.count === 0) {
    return kept === 1
      ? "The other track keeps its transcript."
      : `The other ${kept} tracks keep their transcripts.`;
  }
  const { count, language } = restale;
  if (kept === 0) {
    return count === 1
      ? `The other track will be re-transcribed in ${language}.`
      : `The other ${count} tracks will be re-transcribed in ${language}.`;
  }
  return `${count} of the other ${count + kept} tracks will be re-transcribed in ${language}; the rest keep their transcripts.`;
}

function whoHasNewAudio(names: readonly string[]): string {
  return names.length <= 2 ? joined(names) : `${names.length} tracks`;
}

function whatIsNew({ newNames, newFileCount, replaced }: RerunPlan): string {
  const who = whoIsNew(newNames);
  if (!replaced)
    return `${who} added, ${plural(newFileCount, "file", "files")}`;
  return newNames.length === 1
    ? `${who}’s audio was replaced`
    : `${whoHasNewAudio(newNames)} have new audio`;
}

function withoutTranscribing({ newNames, replaced }: RerunPlan): string {
  if (!replaced) {
    return `${whoIsNew(newNames)} will have no transcript or suggestions.`;
  }
  const who = whoHasNewAudio(newNames);
  return replaced === newNames.length
    ? `${who} ${newNames.length === 1 ? "keeps" : "keep"} the words from the audio before.`
    : `${who} will have no transcript of the new audio.`;
}

function transcribeScope(plan: RerunPlan, who: string): string {
  const { kept, restale } = plan;
  const redone = restale?.count ?? 0;
  const parts: string[] = [];
  if (restale && redone > 0) {
    const earlier = `${redone} earlier ${redone === 1 ? "track" : "tracks"}`;
    const people = plan.newNames.length === 2 ? plan.newNames.join(", ") : who;
    parts.push(
      `${people} and ${earlier} · re-transcribing in ${restale.language}`,
    );
    if (kept > 0) parts.push(`${kept} kept`);
  } else {
    parts.push(`${who} only · ${kept} kept`);
  }
  if (plan.handFixes) {
    parts.push(`Hand fixes kept in ${plan.handFixes.language}`);
  }
  return parts.join(" · ");
}

export function planRows(plan: RerunPlan): ReadyRowData[] {
  const who = plan.replaced
    ? whoHasNewAudio(plan.newNames)
    : whoIsNew(plan.newNames);
  const scope = transcribeScope(plan, who);
  const total = plan.kept + (plan.restale?.count ?? 0) + plan.newNames.length;
  const joins = plan.replaced
    ? `All ${total} tracks`
    : `All ${total} tracks, ${who} ${plan.newNames.length === 1 ? "joins" : "join"}`;
  // Only Transcribe skips tracks that already have results (#2890 covers the
  // rest), so only it says "kept"; the other rows say what runs on all.
  const everyone = `All ${total} tracks`;
  const are = plan.newNames.length === 1 ? "is" : "are";
  const consequence: Partial<Record<ReadyRowId, string>> = {
    transcribe: `Skipped this time. ${withoutTranscribing(plan)}`,
    align: `Skipped this time. ${who} ${are} not lined up with the others.`,
    clean: `Skipped this time. ${who} ${are} not cleaned or levelled.`,
    suggest: plan.soundScanTime
      ? "Skipped this time. Filler and pause analysis and sound actions are skipped."
      : "Skipped this time. Filler and pause analysis is skipped.",
  };
  const row = (id: ReadyRowId, detail: string): ReadyRowData => {
    const settings = plan.settings;
    if (!settings) return { id, state: "queued", title: ROW_TITLE[id] };
    const operations = enabledPlanOperations(settings, id);
    if (operations.length === 0) {
      return {
        id,
        state: "queued",
        title: ROW_TITLE[id],
        detail: "Off in Advanced",
      };
    }
    const configured = PLAN_OPERATIONS[id].filter((operation) =>
      pathAllows(settings, operation),
    );
    const partial = operations.length < configured.length;
    const selected = operations
      .map((operation, index) =>
        index === 0 ? operation.label : operation.label.toLowerCase(),
      )
      .join(", ");
    if (plan.skipped.has(id)) {
      return {
        id,
        state: "queued",
        title: ROW_TITLE[id],
        detail: partial
          ? `Skipped this time. ${selected} will not run.`
          : consequence[id],
        action: { label: "Include", run: "include" },
      };
    }
    return {
      id,
      state: "queued",
      title: ROW_TITLE[id],
      detail: partial ? `${everyone} · ${selected}` : detail,
      action: { label: "Skip", run: "skip" },
    };
  };
  const suggestRow = (): ReadyRowData => {
    const time = plan.soundScanTime;
    if (!time || !plan.settings) return row("suggest", "Whole episode");
    const analysis = enabledPlanOperations(plan.settings, "suggest").length > 0;
    if (analysis)
      return row("suggest", `Whole episode · sound actions take ${time}`);
    if (plan.skipped.has("suggest"))
      return {
        id: "suggest",
        state: "queued",
        title: ROW_TITLE.suggest,
        detail: "Skipped this time. Apply sound actions will not run.",
        action: { label: "Include", run: "include" },
      };
    return {
      id: "suggest",
      state: "queued",
      title: ROW_TITLE.suggest,
      detail: `Apply sound actions · Whole episode · ${time}`,
      action: { label: "Skip", run: "skip" },
    };
  };
  return [
    {
      id: "add",
      state: "done",
      title: ROW_TITLE.add,
      detail: whatIsNew(plan),
    },
    row("transcribe", scope),
    row("align", joins),
    row("clean", everyone),
    suggestRow(),
  ];
}

type RowWork = { operation: PlanOperation; timing: PipelineStepTiming };
export type TerminalRowResult =
  | {
      kind: "performed";
      work: readonly [RowWork, ...RowWork[]];
      partial: boolean;
      skippedLabels: readonly string[];
    }
  | { kind: "omitted"; detail: "Skipped this run" | "Not run this time" };

export function terminalRowResult(
  job: PipelineJobSnapshot | null,
  row: ReadyRowId,
): TerminalRowResult | null {
  if (job?.status !== "ok" || row === "add") return null;
  const operations = ownOperations(row);
  const work = operations.flatMap((operation): RowWork[] => {
    const timing = job.steps.find(
      (step) =>
        step.name === operation.step &&
        step.status === "ok" &&
        !(operation.optional && step.summary?.startsWith("skipped")),
    );
    return timing ? [{ operation, timing }] : [];
  });
  const [first, ...rest] = work;
  if (first) {
    const missing = operations.filter(
      (operation) =>
        !operation.optional &&
        !work.some((done) => done.operation === operation),
    );
    return {
      kind: "performed",
      work: [first, ...rest],
      partial: missing.length > 0,
      skippedLabels: missing
        .filter((operation) => job.skip_steps?.includes(operation.step))
        .map((operation) => operation.label),
    };
  }
  return {
    kind: "omitted",
    detail: operations.every((operation) =>
      job.skip_steps?.includes(operation.step),
    )
      ? "Skipped this run"
      : "Not run this time",
  };
}

export function plainRowSentence(
  row: "align" | "clean",
  sourceCount: number,
): string {
  if (row === "align") {
    if (sourceCount === 1) return "One track, nothing to line up";
    return sourceCount === 2
      ? "Both tracks lined up"
      : `All ${sourceCount} tracks lined up`;
  }
  if (sourceCount === 1) return "Cleaned and levelled the track";
  return sourceCount === 2
    ? "Cleaned and levelled both tracks"
    : `Cleaned and levelled all ${sourceCount} tracks`;
}

type TerminalWorkDetail = { detail: string; details?: string };

export function terminalWorkDetail(
  result: Extract<TerminalRowResult, { kind: "performed" }>,
  row: ReadyRowId,
  fallback: string,
): TerminalWorkDetail {
  const work = result.work.map(({ operation, timing }) => ({
    operation,
    timing,
    summary:
      operation.step === "apply_sound_actions" &&
      timing.summary === "no non-speech sounds to act on"
        ? "No sounds matched the selected actions"
        : timing.summary,
  }));
  const reuse = reuseFromSteps(result.work.map(({ timing }) => timing));
  if (result.partial) {
    const raw = work
      .map(({ operation, timing, summary }) => {
        const detail =
          reuseFromSteps([timing]) ??
          summary ??
          (operation.step === "analyze_fillers_pauses" ? fallback : undefined);
        return detail ? `${operation.label} · ${detail}` : operation.label;
      })
      .join(" · ");
    if (row === "suggest") return { detail: raw };
    const verbs = result.work.flatMap(({ operation }) =>
      operation.plain ? [operation.plain] : [],
    );
    const plain = verbs.length
      ? `Partly done: ${verbs.join(", ")}`
      : "Partly done";
    return {
      detail: reuse ? `${plain} · ${reuse}` : plain,
      details: result.skippedLabels.length
        ? `${raw} · Skipped this run: ${result.skippedLabels.join(", ")}`
        : raw,
    };
  }
  const raw = work
    .filter(({ operation }) => !operation.optional)
    .map(({ summary }) => summary)
    .filter(Boolean)
    .join(" · ");
  if (row === "suggest") return { detail: reuse ?? (raw || fallback) };
  return { detail: reuse ?? fallback, details: raw || undefined };
}

function spokenDuration(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  if (hours > 0)
    return minutes > 0 ? `${hours} h ${minutes} min` : `${hours} h`;
  if (minutes > 0)
    return rest > 0 ? `${minutes} min ${rest} s` : `${minutes} min`;
  return `${rest} s`;
}

/**
 * The one line under the title after a run that reused results. Count only
 * the steps that report reuse, and name transcripts when only they report.
 */
export function reuseNote(job: PipelineJobSnapshot | null): string | undefined {
  if (job?.status !== "ok") return undefined;
  let reused = 0;
  let total = 0;
  let transcriptsOnly = true;
  for (const step of job.steps) {
    if (!step.reuse) continue;
    const count = step.reuse.reused + step.reuse.recomputed;
    if (count === 0) continue;
    reused += step.reuse.reused;
    total += count;
    transcriptsOnly &&= step.name === "transcribe_tracks";
  }
  if (reused <= 0 || total <= 0) return undefined;
  const results = transcriptsOnly
    ? plural(total, "transcript", "transcripts")
    : plural(total, "reported result", "reported results");
  return `Done in ${spokenDuration(job.elapsed_sec)}. Reused ${reused} of ${results}.`;
}

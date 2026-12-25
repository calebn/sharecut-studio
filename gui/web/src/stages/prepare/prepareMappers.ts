import type { StaleTrack } from "../../api";
import { capabilityOf, type NeedTarget } from "../../models";
import { clampUnit } from "../../system/progress";
import type { SourceCardProps } from "../../system/SourceCard";
import type {
  PipelineConfigResponse,
  PipelineJobSnapshot,
  PipelineStepTiming,
} from "../../types/pipeline";
import type { TrackView } from "../../types/project";
import type { StageId } from "../../types/stage";
import { getByPath, setByPath } from "../../utils/configPath";
import { loudnessOf, nearestLoudness } from "../../utils/loudness";
import { plainError } from "../../utils/plainError";
import {
  ALIGN_PLAN_OPERATIONS,
  ownerRow,
  ROW_ACTIVITY,
  ROW_ORDER,
  ROW_STEPS,
  reuseFromSteps,
  windowRow,
} from "../../utils/prepareRows";
import { formatTimeShort } from "../../utils/time";
import { timeLeftText } from "../../utils/timeLeft";
import type { CleanupSettings } from "./PrepareView";
import type { PreparePhase } from "./prepareAnnouncement";
import type { PrepareSession, PrepareSource } from "./prepareTypes";
import type { ReadyRowData, ReadyRowId } from "./ReadyList";
import { isTrackSplittable } from "./splitSpeakersModel";
import { type LanguageStatus, recordedLanguageName } from "./useLanguageStatus";
import { languageName } from "./whisperLanguages";

export const TIGHTEN_INTENSITY_PATH = "tighten.intensity";
const MASTER_LUFS_PATH = "master.integrated_lufs";

function reportsInRow(row: ReadyRowId, step: string): boolean {
  return ROW_STEPS[row].includes(step) && step !== "extract_room_tone_beds";
}

type PlanOperation = {
  step: string;
  label: string;
  plain?: string;
  enabledPath?: string;
  optional?: boolean;
};

const SOUND_OPERATION: PlanOperation = {
  step: "apply_sound_actions",
  label: "Apply sound actions",
  enabledPath: "tighten.apply_non_speech",
};

const PLAN_OPERATIONS: Readonly<Record<ReadyRowId, readonly PlanOperation[]>> =
  {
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

type PlanSettings = Pick<
  PipelineConfigResponse,
  "step_names" | "enabled_steps" | "config"
>;

function pathAllows(settings: PlanSettings, operation: PlanOperation) {
  return (
    !operation.enabledPath ||
    getByPath(settings.config, operation.enabledPath) === true
  );
}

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

const ROW_TITLE: Record<ReadyRowId, string> = {
  add: "Add audio",
  transcribe: "Transcribe",
  align: "Line up tracks",
  clean: "Clean and level",
  suggest: "Find suggestions",
};

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function sourceTracks(tracks: readonly TrackView[]): TrackView[] {
  return tracks.filter((track) => track.role === "dialogue");
}

export function countSourceFiles(tracks: readonly TrackView[]): number {
  const splits = new Set<string>();
  let separateFiles = 0;
  for (const track of tracks) {
    if (track.speaker_split_id && track.speaker_audio_sec !== null) {
      splits.add(track.speaker_split_id);
    } else {
      separateFiles += 1;
    }
  }
  return separateFiles + splits.size;
}

export function hasMedia(track: Pick<TrackView, "media_path">): boolean {
  return Boolean(track.media_path);
}

function mediaName(track: TrackView): string {
  const path = track.media_path;
  if (!path) return track.id;
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || track.id;
}

export function transcriptIndex(
  utterances: readonly { track_id: string; speaker: string }[] | undefined,
  tracks: readonly Pick<TrackView, "id" | "transcribed">[] = [],
): { transcribed: ReadonlySet<string>; voices: ReadonlyMap<string, number> } {
  const speakers = new Map<string, Set<string>>();
  for (const row of utterances ?? []) {
    const set = speakers.get(row.track_id) ?? new Set<string>();
    set.add(row.speaker);
    speakers.set(row.track_id, set);
  }
  const transcribed = new Set(speakers.keys());
  for (const track of tracks) if (track.transcribed) transcribed.add(track.id);
  return {
    transcribed,
    voices: new Map([...speakers].map(([id, set]) => [id, set.size])),
  };
}

export type SplitProgress = { detail?: string; progress?: number };

type SessionsInput = {
  tracks: readonly TrackView[];
  transcribed: ReadonlySet<string>;
  /** A host may split; a review guest may not. */
  mayManage: boolean;
  ingestBusy: boolean;
  playingId: string | null;
  splitting: Readonly<Record<string, SplitProgress>>;
  splitFailed: Readonly<Record<string, string>>;
  /** Tracks whose split stopped for a missing model, which the card asks for in place. */
  splitNeeds?: Readonly<Record<string, NeedTarget>>;
  job: PipelineJobSnapshot | null;
  /** Tracks added to a project that already ran, not processed yet. */
  newTrackIds?: ReadonlySet<string>;
};

/** Any unsplit dialogue track with audio offers Split speakers to a host (#5840). */
function offersSplit(
  track: TrackView,
  input: Pick<SessionsInput, "mayManage">,
): boolean {
  return isTrackSplittable(track, input.mayManage);
}

function audioTime(track: TrackView): string | undefined {
  const seconds = track.speaker_audio_sec ?? track.duration_sec;
  return seconds != null && (seconds > 0 || track.speaker_audio_sec === 0)
    ? `${formatTimeShort(seconds)} of audio`
    : undefined;
}

function sourceState(
  track: TrackView,
  input: SessionsInput,
): { state: SourceCardProps["state"]; cause?: string; model?: NeedTarget } {
  const model = input.splitNeeds?.[track.id];
  if (model) return { state: "failed", model };
  const failure = input.splitFailed[track.id];
  if (failure) return { state: "failed", cause: failure };
  if (input.splitting[track.id]) return { state: "splitting" };
  if (!hasMedia(track)) {
    return input.ingestBusy
      ? { state: "uploading" }
      : { state: "failed", cause: "This track has no audio yet." };
  }
  if (input.ingestBusy && !(track.duration_sec && track.duration_sec > 0)) {
    return { state: "probing" };
  }
  if (!track.speaker?.trim()) return { state: "needs-name" };
  return { state: input.newTrackIds?.has(track.id) ? "new" : "ready" };
}

function prepareSource(track: TrackView, input: SessionsInput): PrepareSource {
  const splittable = offersSplit(track, input);
  const { state, cause, model } = sourceState(track, input);
  const split = input.splitting[track.id];
  return {
    id: track.id,
    state,
    name: track.speaker?.trim() ?? "",
    fileName: mediaName(track),
    audioTime: audioTime(track),
    playing: input.playingId === track.id,
    canSplit: splittable,
    splitDetail: split?.detail,
    progress: split?.progress,
    cause,
    model,
  };
}

function sessionStatus(
  input: SessionsInput,
  sources: readonly TrackView[],
): Pick<PrepareSession, "status" | "progress"> {
  const job = input.job;
  if (isLive(job)) {
    const transcribe = rowOutcome(job, "transcribe");
    if (transcribe?.state === "done") return { status: "done" };
    if (transcribe?.state === "running") {
      return {
        status: "running",
        progress: rowProgress(job, "transcribe")?.value,
      };
    }
    if (transcribe?.state === "queued" && !transcribe.skipped) {
      return { status: "running" };
    }
  }
  const agentRun = endedAgentRun(job);
  if (agentRun ? ownFailure(agentRun, "transcribe") : job?.status === "error") {
    return { status: "failed" };
  }
  if (sources.some((t) => input.newTrackIds?.has(t.id))) {
    return { status: "new" };
  }
  const done =
    sources.length > 0 && sources.every((t) => input.transcribed.has(t.id));
  return { status: done ? "done" : "idle" };
}

/**
 * The Sources column. Imports are grouped into one session for now: the
 * project does not say which recording session a track came from, so true
 * sessions wait for the Record flow to leave that on the track.
 */
export function prepareSessions(input: SessionsInput): PrepareSession[] {
  const sources = sourceTracks(input.tracks);
  if (sources.length === 0) return [];
  const names = new Set(
    sources.map((t) => t.speaker?.trim().toLowerCase()).filter(Boolean),
  );
  const longest = Math.max(0, ...sources.map((t) => t.duration_sec ?? 0));
  return [
    {
      id: "session-1",
      title: "Session 1",
      people: Math.max(names.size, 1),
      takes: sources.length,
      duration: formatTimeShort(longest),
      target: "end",
      targetLocked: true,
      ...sessionStatus(input, sources),
      sources: sources.map((track) => prepareSource(track, input)),
    },
  ];
}

export type ReadyInput = {
  sourceCount: number;
  fileCount: number;
  enabledSteps?: readonly string[];
  ingestBusy: boolean;
  transcribed: boolean;
  /** The job was seen with the audio on the tracks now, so it covered every source. */
  jobCoversMedia?: boolean;
  /** A run is being started (auto-run waiting on the slot, or the POST in flight). */
  starting: boolean;
  /** A run was refused because another job holds the pipeline slot. */
  waiting?: boolean;
  waitingForSetup?: boolean;
  /** Starting the run failed for a reason other than a busy slot. */
  startError?: string | null;
  job: PipelineJobSnapshot | null;
  pendingSuggestions: number;
  /** The model a run stopped for: the Transcribe row shows its Model need row. */
  model: NeedTarget | null;
  /** Word timing is missing: the Transcribe row shows its Model need row. */
  approximateTiming: NeedTarget | null;
  /** This device has no word aligner to get: the note stands alone and the row is done. */
  wordTimingUnsupported?: boolean;
  /** A re-transcribe waits on whether to keep hand fixes. */
  keepFixes: { names: readonly string[] } | null;
  /**
   * Audio was added to a project that already ran and nothing has started:
   * the rows are the plan. Left out while a run starts, waits, asks for a
   * model or has failed to start.
   */
  plan?: RerunPlan | null;
  soundScanTime?: string | null;
};

/** What the next run would do when audio was added after a finished run. */
export type RerunPlan = {
  /** Who is new: speaker names, else track labels. */
  newNames: readonly string[];
  newFileCount: number;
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

function planRows(plan: RerunPlan): ReadyRowData[] {
  const who = whoIsNew(plan.newNames);
  const scope = transcribeScope(plan, who);
  const total = plan.kept + (plan.restale?.count ?? 0) + plan.newNames.length;
  const joins = `All ${total} tracks, ${who} ${plan.newNames.length === 1 ? "joins" : "join"}`;
  // Only Transcribe skips tracks that already have results (#2890 covers the
  // rest), so only it says "kept"; the other rows say what runs on all.
  const everyone = `All ${total} tracks`;
  const are = plan.newNames.length === 1 ? "is" : "are";
  const consequence: Partial<Record<ReadyRowId, string>> = {
    transcribe: `Skipped this time. ${who} will have no transcript or suggestions.`,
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
      detail: `${who} added, ${plural(plan.newFileCount, "file", "files")}`,
    },
    row("transcribe", scope),
    row("align", joins),
    row("clean", everyone),
    suggestRow(),
  ];
}

function reuseDetail(
  job: PipelineJobSnapshot | null,
  row: ReadyRowId,
): string | undefined {
  return reuseFromSteps(
    (job?.steps ?? []).filter((step) => reportsInRow(row, step.name)),
  );
}

type RowWork = { operation: PlanOperation; timing: PipelineStepTiming };
type TerminalRowResult =
  | {
      kind: "performed";
      work: readonly [RowWork, ...RowWork[]];
      partial: boolean;
      skippedLabels: readonly string[];
    }
  | { kind: "omitted"; detail: "Skipped this run" | "Not run this time" };

function ownOperations(row: ReadyRowId): readonly PlanOperation[] {
  return row === "suggest"
    ? [...PLAN_OPERATIONS.suggest, SOUND_OPERATION]
    : PLAN_OPERATIONS[row];
}

function terminalRowResult(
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

function plainRowSentence(row: "align" | "clean", sourceCount: number): string {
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

function terminalWorkDetail(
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

type Outcome = {
  state: "queued" | "running" | "done" | "failed";
  error?: string;
  skipped?: true;
};

function isLive(job: PipelineJobSnapshot | null): boolean {
  return job?.status === "running" || job?.status === "queued";
}

export type RowProgress = { value: number; detail?: string; etaSec?: number };

export function rowProgress(
  job: PipelineJobSnapshot | null,
  row: ReadyRowId,
): RowProgress | undefined {
  const figure = job?.step_progress;
  if (!job || !figure || !isLive(job) || figure.total <= 1) return undefined;
  if (rowOutcome(job, row)?.state !== "running") return undefined;
  if (windowRow(figure.step, job.skip_steps) !== row) return undefined;
  const reporting = job.steps.find((step) => step.name === figure.step);
  if (reporting?.status !== "running") return undefined;
  return {
    value: clampUnit(figure.fraction),
    ...(figure.unit === "tracks" && figure.total > 1
      ? { detail: `${figure.current} of ${figure.total} done` }
      : {}),
    ...(figure.unit === "seconds" && figure.eta_sec != null
      ? { etaSec: figure.eta_sec }
      : {}),
  };
}

function withProgress(
  detail: string,
  progress: RowProgress | undefined,
): Pick<ReadyRowData, "detail" | "progress"> {
  if (!progress) return { detail };
  const words = [detail, progress.detail, timeLeftText(progress.etaSec)];
  return {
    detail: words.filter(Boolean).join(", "),
    progress: progress.value,
  };
}

export function rowOutcome(
  job: PipelineJobSnapshot | null,
  row: ReadyRowId,
): Outcome | null {
  if (!job) return null;
  const mine = job.steps.filter(
    (step) => windowRow(step.name, job.skip_steps) === row,
  );
  const failed = job.steps.find(
    (step) => step.status === "error" && ownerRow(step.name) === row,
  );
  if (failed) {
    return {
      state: "failed",
      error: failed.error ?? job.error ?? "This step did not finish.",
    };
  }
  if (mine.some((step) => step.status === "running")) {
    return { state: "running" };
  }
  const terminal = terminalRowResult(job, row);
  if (terminal)
    return { state: terminal.kind === "performed" ? "done" : "queued" };
  const operations = ownOperations(row);
  const reportedOwnWork = job.steps.some(
    (step) =>
      operations.some((operation) => operation.step === step.name) &&
      ["ok", "running", "error"].includes(step.status),
  );
  if (
    operations.length > 0 &&
    !reportedOwnWork &&
    operations.every((operation) => job.skip_steps?.includes(operation.step))
  ) {
    return { state: "queued", skipped: true };
  }
  const later = ROW_ORDER.slice(ROW_ORDER.indexOf(row) + 1);
  const movedOn = job.steps.some((step) =>
    later.some((id) => windowRow(step.name, job.skip_steps) === id),
  );
  if (job.status === "ok" || movedOn) return { state: "done" };
  if (job.status === "error" || job.status === "cancelled") {
    const reached = mine.length > 0;
    return reached
      ? { state: "done" }
      : {
          state: "failed",
          error:
            job.status === "cancelled"
              ? "Stopped before this step."
              : (job.error ?? "An earlier step did not finish."),
        };
  }
  return { state: mine.length > 0 ? "running" : "queued" };
}

function stepSummary(
  job: PipelineJobSnapshot | null,
  row: ReadyRowId,
): string | undefined {
  const step = job?.steps.find((s) => reportsInRow(row, s.name) && s.summary);
  return step?.summary ?? undefined;
}

/**
 * The assistant's run, once it has failed or stopped. It asked for its own
 * steps and settings, so Prepare reports only a step of a row that failed and
 * offers no retry: Prepare's own run is every step, unattended (#3125).
 */
function endedAgentRun(
  job: PipelineJobSnapshot | null,
): PipelineJobSnapshot | null {
  return job?.agent_run &&
    (job.status === "error" || job.status === "cancelled")
    ? job
    : null;
}

function ownFailure(job: PipelineJobSnapshot, row: ReadyRowId): Outcome | null {
  const failed = job.steps.find(
    (step) => step.status === "error" && ownerRow(step.name) === row,
  );
  return failed
    ? {
        state: "failed",
        error: failed.error ?? job.error ?? "This step did not finish.",
      }
    : null;
}

function failedRow(
  id: ReadyRowId,
  error: string,
  detail?: string,
  retry = true,
): ReadyRowData {
  const plain = plainError(error);
  return {
    id,
    state: "failed",
    title: ROW_TITLE[id],
    detail: detail ?? plain,
    action: retry ? { label: "Try again", run: "try-again" } : undefined,
    details: error === plain ? undefined : error,
  };
}

/** The job's `error_code` when a run would have replaced hand fixes. */
export const OVERWRITE_REFUSED = "transcript_overwrite_refused";

function idleTranscribeDetail(
  input: ReadyInput,
  job: ReadyInput["job"],
): string {
  const status =
    job && input.jobCoversMedia ? "Not transcribed yet" : "Not started";
  const promisedSteps = ["transcribe_tracks", "clean_audio", "balance_tracks"];
  if (input.sourceCount > 1) promisedSteps.push("align_tracks");
  const enabledSteps = input.enabledSteps;
  const hasAllPromisedSteps =
    !enabledSteps || promisedSteps.every((step) => enabledSteps.includes(step));
  const what = hasAllPromisedSteps
    ? input.sourceCount === 1
      ? "Transcribes your audio, then cleans and levels it."
      : "Transcribes your audio, then lines up, cleans and levels the tracks."
    : "Runs the steps selected in Advanced.";
  return `${status}. ${what} Time depends on this computer.`;
}

export function readyRows(input: ReadyInput): ReadyRowData[] {
  if (input.sourceCount === 0) return [];
  if (input.plan) return planRows(input.plan);
  // A finished run says nothing about audio that arrived after it, unless it
  // ran on this audio and a source simply has no speech to show.
  const agentRun = endedAgentRun(input.job);
  const job =
    agentRun ||
    (input.job?.status === "ok" && !input.transcribed && !input.jobCoversMedia)
      ? null
      : input.job;
  const outcomeOf = (row: ReadyRowId) =>
    agentRun ? ownFailure(agentRun, row) : rowOutcome(job, row);
  const failed = (id: ReadyRowId, error: string, detail?: string) =>
    failedRow(id, error, detail, !agentRun);
  const live = isLive(job);
  const jobless = job === null;
  const settled = jobless && input.transcribed && !input.starting;
  const rows: ReadyRowData[] = [];

  const files = plural(input.fileCount, "file", "files");
  const addOutcome = outcomeOf("add");
  if (input.ingestBusy || addOutcome?.state === "running") {
    rows.push({
      id: "add",
      state: "running",
      title: ROW_TITLE.add,
      detail: "Adding files",
    });
  } else if (addOutcome?.state === "failed") {
    rows.push(failed("add", addOutcome.error ?? ""));
  } else {
    rows.push({
      id: "add",
      state: "done",
      title: ROW_TITLE.add,
      detail: files,
    });
  }

  const transcribe = outcomeOf("transcribe");
  const terminalTranscribe = terminalRowResult(job, "transcribe");
  const speakers = plural(input.sourceCount, "speaker", "speakers");
  if (input.waitingForSetup && !live && !input.model) {
    rows.push({
      id: "transcribe",
      state: "queued",
      title: ROW_TITLE.transcribe,
      detail: "Waiting for setup",
    });
  } else if (input.model) {
    rows.push({
      id: "transcribe",
      state: "needs-you",
      title: ROW_TITLE.transcribe,
      detail: `Waiting for ${capabilityOf(input.model.id, input.model.label).what}`,
      model: input.model,
    });
  } else if (input.keepFixes) {
    const who = input.keepFixes.names.join(", ");
    rows.push({
      id: "transcribe",
      state: "needs-you",
      title: ROW_TITLE.transcribe,
      detail: who ? `You fixed words on ${who}` : "You fixed words",
      body: {
        kind: "keep-fixes",
        text: "Transcribing again would change words you fixed by hand. Keep them, or replace them with the new transcript.",
      },
    });
  } else if (input.waiting && !live) {
    rows.push({
      id: "transcribe",
      state: "needs-you",
      title: ROW_TITLE.transcribe,
      detail:
        "Another job is running. This starts when it finishes, or press Run to try now.",
      action: { label: "Run", run: "try-again" },
    });
  } else if (input.startError && !live) {
    rows.push(failedRow("transcribe", input.startError));
  } else if (transcribe?.state === "failed") {
    rows.push(
      job?.error_code === OVERWRITE_REFUSED
        ? failed(
            "transcribe",
            transcribe.error ?? "",
            "The audio changed on a track with hand fixes.",
          )
        : failed("transcribe", transcribe.error ?? ""),
    );
  } else if (transcribe?.state === "running") {
    rows.push({
      id: "transcribe",
      state: "running",
      title: ROW_TITLE.transcribe,
      ...withProgress(
        `Listening to ${plural(input.sourceCount, "track", "tracks")}`,
        rowProgress(job, "transcribe"),
      ),
    });
  } else if (
    transcribe?.state === "done" ||
    settled ||
    ((terminalTranscribe?.kind === "omitted" || transcribe?.skipped) &&
      input.transcribed)
  ) {
    const kept = terminalTranscribe?.kind === "omitted" || transcribe?.skipped;
    const noWords =
      input.jobCoversMedia &&
      !kept &&
      !job?.skip_steps?.includes("transcribe_tracks") &&
      terminalTranscribe?.kind === "performed" &&
      terminalTranscribe.work.some(({ timing }) =>
        /^\d+ processed, \d+ reused, 0 words(?:,|$)/.test(timing.summary ?? ""),
      )
        ? "No words found in this run"
        : undefined;
    const reuse = reuseDetail(job, "transcribe");
    const approximateDetail = `${kept ? "Existing transcripts kept" : (noWords ?? "Transcribed")}. Word timing is approximate, so cuts may clip word edges.`;
    rows.push(
      input.approximateTiming
        ? {
            id: "transcribe",
            state: input.wordTimingUnsupported ? "done" : "needs-you",
            title: ROW_TITLE.transcribe,
            detail: approximateDetail,
            ...(terminalTranscribe?.kind === "omitted"
              ? { runDisposition: "omitted" as const }
              : {}),
            ...(input.wordTimingUnsupported
              ? {}
              : {
                  model: input.approximateTiming,
                  modelGetAction: "get-word-timing" as const,
                }),
          }
        : {
            id: "transcribe",
            state: "done",
            title: ROW_TITLE.transcribe,
            detail: kept
              ? "Existing transcripts kept"
              : noWords
                ? [noWords, reuse].filter(Boolean).join(" · ")
                : (reuse ?? speakers),
            ...(terminalTranscribe?.kind === "omitted"
              ? { runDisposition: "omitted" as const }
              : {}),
          },
    );
  } else if (transcribe?.skipped) {
    rows.push({
      id: "transcribe",
      state: "queued",
      title: ROW_TITLE.transcribe,
      detail: "Skipped this run",
    });
  } else if (terminalTranscribe?.kind === "omitted") {
    rows.push({
      id: "transcribe",
      state: "queued",
      title: ROW_TITLE.transcribe,
      detail: terminalTranscribe.detail,
      runDisposition: "omitted",
    });
  } else {
    rows.push({
      id: "transcribe",
      state: "queued",
      title: ROW_TITLE.transcribe,
      detail:
        input.starting || live
          ? "Starts in a moment"
          : idleTranscribeDetail(input, job),
      action:
        input.starting || live || input.ingestBusy
          ? undefined
          : { label: "Prepare audio", run: "try-again" },
    });
  }

  const fallback: Record<"align" | "clean" | "suggest", string> = {
    align: plainRowSentence("align", input.sourceCount),
    clean: plainRowSentence("clean", input.sourceCount),
    suggest:
      input.pendingSuggestions > 0
        ? plural(input.pendingSuggestions, "suggestion", "suggestions")
        : "None to decide yet",
  };
  const tail = {
    align: reuseDetail(job, "align") ?? fallback.align,
    clean: reuseDetail(job, "clean") ?? fallback.clean,
    suggest: fallback.suggest,
  };
  for (const id of ["align", "clean", "suggest"] as const) {
    const outcome = outcomeOf(id);
    const terminal = terminalRowResult(job, id);
    if (outcome?.state === "failed") {
      rows.push(failed(id, outcome.error ?? ""));
    } else if (outcome?.state === "running") {
      rows.push({
        id,
        state: "running",
        title: ROW_TITLE[id],
        ...withProgress(ROW_ACTIVITY[id], rowProgress(job, id)),
      });
    } else if (outcome?.skipped) {
      rows.push({
        id,
        state: "queued",
        title: ROW_TITLE[id],
        detail: "Skipped this run",
      });
    } else if (terminal?.kind === "omitted") {
      rows.push({
        id,
        state: "queued",
        title: ROW_TITLE[id],
        detail: terminal.detail,
        runDisposition: "omitted",
      });
    } else if (terminal?.kind === "performed") {
      rows.push({
        id,
        state: "done",
        title: ROW_TITLE[id],
        ...terminalWorkDetail(terminal, id, fallback[id]),
        ...(terminal.partial ? { runDisposition: "partial" as const } : {}),
      });
    } else if (outcome?.state === "done" || settled) {
      rows.push({
        id,
        state: "done",
        title: ROW_TITLE[id],
        detail: tail[id],
        ...(id === "suggest" ? {} : { details: stepSummary(job, id) }),
      });
    } else {
      rows.push({
        id,
        state: "queued",
        title: ROW_TITLE[id],
        ...(id === "suggest" && input.soundScanTime
          ? { detail: `Sound actions take ${input.soundScanTime}` }
          : {}),
      });
    }
  }
  return rows;
}

export type StoppedRun = {
  status: "error" | "cancelled";
  error: string | null;
};

export function readySummary(
  rows: readonly ReadyRowData[],
  newAudio = false,
  stoppedRun?: StoppedRun,
): string {
  if (rows.length === 0) return "";
  if (newAudio) return "Getting ready: new audio waiting";
  const failed = rows.find((row) => row.state === "failed");
  if (failed) return `Getting ready: ${failed.title} failed`;
  if (stoppedRun)
    return stoppedRun.status === "cancelled"
      ? "Getting ready: processing stopped"
      : "Getting ready: processing failed";
  const done = rows.filter((row) => row.state === "done").length;
  const needs = rows.filter((row) => row.state === "needs-you");
  if (
    needs.length === 0 &&
    rows.some((row) => row.runDisposition !== undefined) &&
    rows.every(
      (row) =>
        row.state === "done" ||
        (row.state === "queued" && row.runDisposition === "omitted"),
    )
  ) {
    return "Getting ready: selected work finished";
  }
  if (done === rows.length) return "Getting ready: all done";
  const progress = `Getting ready: ${done} of ${rows.length} done`;
  if (needs.length === 0) return progress;
  return needs.length === 1
    ? `${progress}, ${needs[0]?.title ?? ""} needs you`
    : `${progress}, ${needs.length} need you`;
}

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
  failure?: { step: string; cause: string };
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

export function trackLabel(track: Pick<TrackView, "label" | "id">): string {
  return track.label || track.id;
}

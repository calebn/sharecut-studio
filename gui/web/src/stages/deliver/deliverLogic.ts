import { capabilityOf } from "../../models";
import type { StatusRowState } from "../../system/StatusRow";
import { formatCutsSaved } from "../../system/seconds";
import type { StageId } from "../../types/stage";
import type { ModelNeeded } from "../../utils/apiError";
import { nextChapterTitle } from "../../utils/chapterRules";
import { type LoudnessId, loudnessOf } from "../../utils/loudness";
import { type ClipWord, normaliseWords } from "./clipTrim";

export type FormatId = string;

export type FormatOption = {
  id: FormatId;
  label: string;
  bytesPerSecond: number;
  unavailableReason?: string;
  guidance?: string;
};

export const WAV_BYTES_PER_SECOND = 176_400;
export const LOSSLESS_BYTES_PER_SECOND = 97_000;
export const COMPRESSED_BYTES_PER_SECOND = 16_000;

/** Bytes per second of the written file; the server gives exact sizes after export. */
export const FORMATS: readonly FormatOption[] = [
  { id: "mp3", label: "MP3", bytesPerSecond: COMPRESSED_BYTES_PER_SECOND },
  { id: "wav", label: "WAV", bytesPerSecond: WAV_BYTES_PER_SECOND },
  { id: "flac", label: "FLAC", bytesPerSecond: LOSSLESS_BYTES_PER_SECOND },
];

export type { LoudnessId };

/** Whole episode, or the part between In and Out in seconds. */
export type ExportPart =
  | { mode: "whole" }
  | { mode: "part"; start: number; end: number; name?: string };

export function partSeconds(part: ExportPart, total: number): number {
  return part.mode === "whole" ? total : Math.max(0, part.end - part.start);
}

/**
 * In and Out stay inside the episode and keep at least a second between them. The one
 * that was `set` stays where it was put, and the other one makes room.
 */
export function clampPart(
  next: { start: number; end: number; name?: string },
  total: number,
  set: "start" | "end" = "start",
): ExportPart {
  const gap = Math.min(1, total);
  if (set === "end") {
    const end = Math.max(Math.min(total, next.end), gap);
    const start = Math.min(Math.max(0, next.start), end - gap);
    return { ...next, mode: "part", start, end };
  }
  const start = Math.min(Math.max(0, next.start), total - gap);
  const end = Math.max(Math.min(total, next.end), start + gap);
  return { ...next, mode: "part", start, end };
}

export function estimateBytes(
  format: FormatId,
  seconds: number,
  formats: readonly FormatOption[] = FORMATS,
): number {
  const entry = formats.find((f) => f.id === format);
  return Math.round((entry?.bytesPerSecond ?? 0) * seconds);
}

export { formatClock } from "../../system/seconds";

export type ReadinessFacts = {
  suggestions: { decided: number; total: number };
  comments: { resolved: number; total: number };
  unsureWordsLeft: number | "pending" | "failed";
  mixUpToDate: boolean;
  /** The mix is current but the transcript is not; the Mix row says so. */
  transcriptOutOfDate?: boolean;
  /** Without it the Loudness row is left out. */
  loudness?: LoudnessId;
  /** Measured by the last export, in LUFS. */
  measuredLufs?: number;
  /** Highest true peak of the last export, in dB. */
  truePeak?: number;
  /** Configured true peak limit, in dB. */
  truePeakLimit?: number;
  /** Server-evaluated QC flag when the last export exceeded its true peak limit. */
  truePeakTooLoud?: boolean;
  chapters: number;
  /** Seconds the edits remove; the same number Review shows. */
  editsSaved: number;
  /** True when pending review is clear and a restorable applied edit can be inspected in Edit. */
  hasRestorableEdits?: boolean;
};

type ReadinessFix = {
  label: string;
  name?: string;
  stage: StageId;
  target?: string;
};

export type ReadinessRow = {
  id: string;
  state: StatusRowState;
  title: string;
  detail: string;
  fix?: ReadinessFix;
};

const fixOf = (
  label: string,
  name: string,
  stage: StageId,
  target: string,
): ReadinessFix => ({ label, name, stage, target });

export function readinessRows(
  facts: ReadinessFacts,
  options?: { editorOnly?: boolean },
): ReadinessRow[] {
  const target = loudnessOf(facts.loudness ?? "podcast").lufs;
  const lufs = (n: number) => `${n.toFixed(1).replace("-", "−")} LUFS`;
  const formatDb = (n: number) => `${n.toFixed(1).replace("-", "−")} dB`;
  const overLimit =
    facts.truePeak !== undefined &&
    (facts.truePeakTooLoud ??
      (facts.truePeakLimit !== undefined
        ? facts.truePeak > facts.truePeakLimit
        : false));
  const openSuggestions = facts.suggestions.total - facts.suggestions.decided;
  const openComments = facts.comments.total - facts.comments.resolved;
  const core: ReadinessRow[] = [
    {
      id: "suggestions",
      state: openSuggestions === 0 ? "done" : "needs-you",
      title: "Suggestions decided",
      detail: `${facts.suggestions.decided} of ${facts.suggestions.total}`,
      fix:
        openSuggestions === 0
          ? undefined
          : fixOf("Fix", "Fix suggestions", "review", "suggestions"),
    },
    {
      id: "comments",
      state: openComments === 0 ? "done" : "needs-you",
      title: "Comments resolved",
      detail: `${facts.comments.resolved} of ${facts.comments.total}`,
      fix:
        openComments === 0
          ? undefined
          : fixOf("Resolve", "Resolve comments", "review", "comments"),
    },
    {
      id: "unsure",
      state: facts.unsureWordsLeft === 0 ? "done" : "needs-you",
      title: "Unsure words checked",
      detail:
        typeof facts.unsureWordsLeft === "number"
          ? `${facts.unsureWordsLeft} left`
          : facts.unsureWordsLeft === "failed"
            ? "The transcript didn't load"
            : "Loading the transcript…",
      fix:
        facts.unsureWordsLeft === 0
          ? undefined
          : fixOf("Fix", "Fix unsure words", "review", "unsure-words"),
    },
    {
      id: "mix",
      state: facts.mixUpToDate ? "done" : "needs-you",
      title: "Mix up to date",
      detail: facts.mixUpToDate
        ? facts.transcriptOutOfDate
          ? "Transcript out of date"
          : "Current"
        : "Edited since the last mix",
      fix: facts.mixUpToDate
        ? undefined
        : { label: "Refresh mix", stage: "edit", target: "mix" },
    },
  ];
  if (options?.editorOnly) return core;
  return [
    ...core,
    ...(facts.loudness === undefined && facts.measuredLufs === undefined
      ? []
      : [
          {
            id: "loudness",
            state: "done" as const,
            title: "Loudness",
            detail:
              facts.measuredLufs === undefined
                ? `${lufs(target)} target, will be checked`
                : lufs(facts.measuredLufs),
          },
        ]),
    {
      id: "peaks",
      state: overLimit ? "needs-you" : "done",
      title:
        facts.truePeakLimit !== undefined
          ? `Peaks under ${formatDb(facts.truePeakLimit)}`
          : "Peak limit",
      detail:
        facts.truePeak === undefined
          ? "Checked on export"
          : overLimit
            ? facts.truePeakLimit !== undefined
              ? `Loudest point ${formatDb(facts.truePeak)}, over the ${formatDb(facts.truePeakLimit)} limit`
              : `Loudest point ${formatDb(facts.truePeak)}, over the peak limit`
            : formatDb(facts.truePeak),
      fix: overLimit ? fixOf("Fix", "Fix peaks", "edit", "peaks") : undefined,
    },
    ...(facts.chapters === 0
      ? []
      : [
          {
            id: "chapters",
            state: "done" as const,
            title: "Chapters",
            detail: String(facts.chapters),
          },
        ]),
    {
      id: "saved",
      state: "done",
      title: "Edits saved",
      detail: formatCutsSaved(facts.editsSaved),
      ...(facts.hasRestorableEdits
        ? {
            fix: {
              label: "Inspect in Edit",
              stage: "edit" as const,
              target: "auto-edits",
            },
          }
        : {}),
    },
  ];
}

export function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

export function thingsLeft(count: number): string {
  return `${plural(count, "thing")} left`;
}

/** Nothing blocks Export, so the sentence only says how much is left. */
export function readinessSummary(rows: readonly ReadinessRow[]): string {
  const open = rows.filter((row) => row.state === "needs-you").length;
  if (open === 0) return "Ready to export";
  return `${thingsLeft(open)}. You can still export.`;
}

export type ReviewHandoff = { label: string; target?: string };

/** Open Review items (suggestions, comments, unsure words) the hand-off leads back to. */
export function reviewHandoff(facts: ReadinessFacts): ReviewHandoff | null {
  const first = readinessRows(facts).find(
    (row) => row.state === "needs-you" && row.fix?.stage === "review",
  );
  if (!first) return null;
  const open =
    facts.suggestions.total -
    facts.suggestions.decided +
    (facts.comments.total - facts.comments.resolved) +
    (typeof facts.unsureWordsLeft === "number" ? facts.unsureWordsLeft : 0);
  return {
    label:
      typeof facts.unsureWordsLeft === "number"
        ? `Review ${plural(open, "open item")}`
        : "Review open items",
    target: first.fix?.target,
  };
}

/** What an export was asked to write; `range` is null for the whole episode. */
export type ExportRequest = {
  settings: EpisodeSettings;
  clips: readonly Pick<Clip, "id" | "start" | "end" | "title">[];
  chapters: readonly Chapter[];
  range: TimeSpan | null;
  edits?: string | null;
  namedTarget?: LoudnessId | null;
};

export type TimeSpan = { start: number; end: number };

export type ExportSettingsStatus = "match" | "different" | "unknown";

export type ExportState =
  | { phase: "never" }
  | { phase: "confirming" }
  | { phase: "part-done"; summary: string }
  | { phase: "needs-model"; model: ModelNeeded }
  | {
      phase: "running";
      progress: number | null;
      detail: string;
      cancelReason?: string;
      cancelError?: string;
    }
  | ({
      when: string;
      exported: ExportRequest;
      summary?: string;
      measured?: string;
    } & (
      | { phase: "done"; settingsStatus?: ExportSettingsStatus }
      | { phase: "unconfirmed" }
      | { phase: "stale"; staleReason?: "edits" | "other" }
    ))
  | {
      phase: "cancelled";
      detail: string;
      when?: string;
      exported?: ExportRequest;
      measured?: string;
    }
  | { phase: "failed"; cause: string };

export type EpisodeSettings = {
  formats: readonly FormatId[];
  loudness: LoudnessId;
  part: ExportPart;
};

/** The range an export writes: a selection passed in wins, else the Deliver In and Out. */
export function planRange(
  part: ExportPart,
  selection?: TimeSpan | null,
): TimeSpan | null {
  if (selection) return selection;
  return part.mode === "part" ? { start: part.start, end: part.end } : null;
}

/** A selection from Edit that cannot be exported falls back to the Deliver In and Out. */
export function validSelection(
  selection: TimeSpan | null | undefined,
  total: number,
): TimeSpan | null {
  if (!selection) return null;
  const { start, end } = selection;
  if (!Number.isFinite(start) || !Number.isFinite(end)) return null;
  const span = { start: Math.max(0, start), end: Math.min(total, end) };
  return span.end > span.start ? span : null;
}

export function exportRequest(
  settings: EpisodeSettings,
  clips: readonly Clip[],
  chapters: readonly Chapter[],
  selection?: TimeSpan | null,
  edits?: string | null,
  namedTarget?: LoudnessId | null,
): ExportRequest {
  return {
    settings,
    clips: clips
      .filter((c) => c.approved)
      .map(({ id, start, end, title }) => ({ id, start, end, title })),
    chapters,
    range: planRange(settings.part, selection),
    ...(edits === undefined ? {} : { edits }),
    ...(namedTarget === undefined ? {} : { namedTarget }),
  };
}

const sameSet = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length &&
  [...a].sort().join("\n") === [...b].sort().join("\n");

function byId<T extends { id: string }>(list: readonly T[]): T[] {
  return [...list].sort((x, y) => x.id.localeCompare(y.id));
}

function sameList<T>(
  a: readonly T[],
  b: readonly T[],
  same: (x: T, y: T) => boolean,
): boolean {
  return a.length === b.length && a.every((item, i) => same(item, b[i] as T));
}

const sameSpan = (a: TimeSpan | null, b: TimeSpan | null) =>
  a === null || b === null ? a === b : a.start === b.start && a.end === b.end;

export type StaleCause = "settings" | "edits" | "chapters" | "clips";

export function staleCauses(
  exported: ExportRequest,
  now: ExportRequest,
  hostedSettings?: ExportSettingsStatus,
): readonly StaleCause[] {
  const a = exported.settings;
  const b = now.settings;
  const sameSettings =
    (hostedSettings === undefined
      ? sameSet(a.formats, b.formats) &&
        a.loudness === b.loudness &&
        exported.namedTarget === now.namedTarget
      : hostedSettings !== "different") &&
    a.part.mode === b.part.mode &&
    (a.part.mode === "whole" ||
      (b.part.mode === "part" &&
        a.part.start === b.part.start &&
        a.part.end === b.part.end &&
        a.part.name === b.part.name)) &&
    sameSpan(exported.range, now.range);
  const sameChapters = sameList(
    byId(exported.chapters),
    byId(now.chapters),
    (x, y) => x.id === y.id && x.at === y.at && x.title === y.title,
  );
  const sameClips = sameList(
    byId(exported.clips),
    byId(now.clips),
    (x, y) =>
      x.id === y.id &&
      x.start === y.start &&
      x.end === y.end &&
      x.title === y.title,
  );
  const causes: StaleCause[] = [];
  if (!sameSettings) causes.push("settings");
  if (exported.edits !== now.edits) causes.push("edits");
  if (!sameChapters) causes.push("chapters");
  if (!sameClips) causes.push("clips");
  return causes;
}

function requestDifference(
  exported: ExportRequest,
  now: ExportRequest,
  hostedSettings?: ExportSettingsStatus,
): "same" | "edits" | "other" {
  const causes = staleCauses(exported, now, hostedSettings);
  if (causes.length === 0) return "same";
  return causes.includes("settings") ? "other" : "edits";
}

export function staleTitle(
  state: Extract<ExportState, { phase: "stale" }>,
  context: { namedFiles: boolean; loudnessChoice?: LoudnessId | null },
): "Export is out of date" | "Edited since export" {
  return context.namedFiles ||
    state.staleReason === "other" ||
    (context.loudnessChoice !== undefined &&
      context.loudnessChoice !== (state.exported.namedTarget ?? null))
    ? "Export is out of date"
    : "Edited since export";
}

/** Whether an export already covers what the page would write now. */
export function coversRequest(
  exported: ExportRequest,
  now: ExportRequest,
): boolean {
  return requestDifference(exported, now) === "same";
}

/** A finished export turns stale when anything it wrote has changed since. */
export function currentExportState(
  state: ExportState,
  ...now: ExportRequest[]
): ExportState {
  const difference = (
    exported: ExportRequest,
    settingsStatus?: ExportSettingsStatus,
  ) => {
    const differences = now.map((request) =>
      requestDifference(exported, request, settingsStatus),
    );
    return differences.includes("same")
      ? "same"
      : differences.includes("edits")
        ? "edits"
        : "other";
  };
  if (state.phase === "done") {
    const reason = difference(state.exported, state.settingsStatus);
    if (reason !== "same")
      return { ...state, phase: "stale", staleReason: reason };
    return state.settingsStatus === "unknown"
      ? { ...state, phase: "unconfirmed" }
      : state;
  }
  if (state.phase === "cancelled" && state.exported && state.when) {
    const reason = difference(state.exported);
    return reason === "same"
      ? state
      : {
          phase: "stale",
          when: state.when,
          exported: state.exported,
          staleReason: reason,
          summary: state.detail,
          measured: state.measured,
        };
  }
  return state;
}

export function partBlocker(
  { start, end }: TimeSpan,
  total: number,
  target: LoudnessId | null,
): string | undefined {
  if (target !== null)
    return "Choose Project default loudness to export a Part.";
  if (
    !Number.isFinite(start) ||
    !Number.isFinite(end) ||
    start < 0 ||
    end > total
  )
    return "Choose In and Out within the episode.";
  if (end <= start) return "Out must come after In.";
  if (end - start < 1) return "Choose a Part at least one second long.";
  return undefined;
}

export function exportBlocker(
  settings: EpisodeSettings,
  state?: ExportState,
  host: Pick<
    ExportOptions,
    | "wavAlwaysWritten"
    | "settingsError"
    | "loading"
    | "blockedReason"
    | "formats"
    | "loudness"
  > = {},
  total = Number.POSITIVE_INFINITY,
): string | undefined {
  if (host.blockedReason) return host.blockedReason;
  if (state?.phase === "confirming")
    return "Answer the replacement question first.";
  if (state?.phase === "needs-model") {
    const { model } = state;
    return `Needs ${capabilityOf(model.id, model.label).what}.`;
  }
  if (host.loading) return "Wait for the settings to load.";
  if (total <= 0) return "Import audio first.";
  const formats = host.formats;
  if (
    formats &&
    settings.formats.some(
      (key) =>
        !formats.some(
          (format) => format.id === key && !format.unavailableReason,
        ),
    )
  )
    return "Remove unavailable formats before exporting.";
  if (
    settings.formats.length === 0 &&
    !host.wavAlwaysWritten &&
    !(host.settingsError && !host.formats?.length)
  )
    return "Choose a format first.";
  return settings.part.mode === "part"
    ? partBlocker(
        settings.part,
        total,
        host.loudness ? host.loudness.choice : null,
      )
    : undefined;
}

export type Chapter = { id: string; at: number; title: string };

const byTime = (a: Chapter, b: Chapter) => a.at - b.at;

export function addChapterAt(
  chapters: readonly Chapter[],
  at: number,
  id: string,
): Chapter[] {
  return [...chapters, { id, at, title: nextChapterTitle(chapters) }].sort(
    byTime,
  );
}

/** Puts a removed chapter back into whatever the list holds now. */
export function restoreChapter(
  chapters: readonly Chapter[],
  chapter: Chapter,
): Chapter[] {
  return chapters.some((c) => c.id === chapter.id)
    ? [...chapters]
    : [...chapters, chapter].sort(byTime);
}

export function retitleChapter(
  chapters: readonly Chapter[],
  id: string,
  title: string,
): Chapter[] {
  return chapters.map((c) => (c.id === id ? { ...c, title } : c));
}

export function retimeChapter(
  chapters: readonly Chapter[],
  id: string,
  at: number,
): Chapter[] {
  return chapters.map((c) => (c.id === id ? { ...c, at } : c)).sort(byTime);
}

const SENTENCE_END = /[.?!\u2026]["'\u201d\u2019)\]]*$/;

/** The first word and each word after one that ends a sentence; `words` need not be sorted. */
export function sentenceStarts(
  words: readonly ClipWord[] | undefined,
): number[] {
  const sorted = normaliseWords(words ?? []);
  return sorted.flatMap((word, index) =>
    index === 0 || SENTENCE_END.test(sorted[index - 1]?.text.trim() ?? "")
      ? [word.start]
      : [],
  );
}

/** The sentence start nearest `at`; with none the time stays. */
export function snapToSentenceStart(
  starts: readonly number[],
  at: number,
): number {
  let best = at;
  let bestGap = Number.POSITIVE_INFINITY;
  for (const start of starts) {
    const gap = Math.abs(start - at);
    if (gap < bestGap) {
      best = start;
      bestGap = gap;
    }
  }
  return best;
}

export function removeChapter(
  chapters: readonly Chapter[],
  id: string,
): Chapter[] {
  return chapters.filter((c) => c.id !== id);
}

/** Three bars from the proposal score; never a decimal. */
export function clipStrength(score: number): 1 | 2 | 3 {
  return score >= 0.7 ? 3 : score >= 0.4 ? 2 : 1;
}

export type Clip = {
  id: string;
  title: string;
  /** Seconds into the episode. */
  start: number;
  end: number;
  score: number;
  approved: boolean;
};

export const clipSeconds = (clip: Clip) => clip.end - clip.start;

export function approveClip(clips: readonly Clip[], id: string): Clip[] {
  return clips.map((c) => (c.id === id ? { ...c, approved: true } : c));
}

export function unapproveClip(clips: readonly Clip[], id: string): Clip[] {
  return clips.map((c) => (c.id === id ? { ...c, approved: false } : c));
}

export function removeClip(clips: readonly Clip[], id: string): Clip[] {
  return clips.filter((c) => c.id !== id);
}

export function retitleClip(
  clips: readonly Clip[],
  id: string,
  title: string,
): Clip[] {
  return clips.map((c) => (c.id === id ? { ...c, title } : c));
}

/** Moves a clip's In or Out, keeping a second between them. */
export function trimClip(
  clips: readonly Clip[],
  id: string,
  edge: "start" | "end",
  at: number,
  total: number,
): Clip[] {
  return clips.map((c) => {
    if (c.id !== id) return c;
    const gap = Math.min(1, c.end - c.start);
    return edge === "start"
      ? { ...c, start: Math.max(0, Math.min(at, c.end - gap)) }
      : { ...c, end: Math.min(total, Math.max(at, c.start + gap)) };
  });
}

export function restoreClip(
  clips: readonly Clip[],
  clip: Clip,
  index: number,
): Clip[] {
  if (clips.some((c) => c.id === clip.id)) return [...clips];
  const next = [...clips];
  next.splice(Math.min(index, next.length), 0, clip);
  return next;
}

/** Names for assistive technology: a blank title becomes "clip 2", a repeated one gets its place. */
export function itemNames(titles: readonly string[], noun: string): string[] {
  return titles.map((title, index) => {
    const name = title.trim();
    if (!name) return `${noun} ${index + 1}`;
    return titles.filter((t) => t.trim() === name).length > 1
      ? `${name} ${index + 1}`
      : name;
  });
}

export type ExportOptions = {
  hideSettings?: boolean;
  formats?: readonly FormatOption[];
  wavAlwaysWritten?: boolean;
  selected?: readonly FormatId[];
  loading?: boolean;
  settingsError?: string;
  blockedReason?: string;
  loudnessNote?: string;
  loudness?:
    | false
    | {
        choice: LoudnessId | null;
        /** The project's configured target in LUFS, which "Project default" means. */
        defaultLufs?: number;
        onChoice: (choice: LoudnessId | null) => void;
      };
  range?: boolean;
  edits?: string;
  onFormats?: (keys: readonly FormatId[]) => void;
  onExportAgain?: () => void;
};

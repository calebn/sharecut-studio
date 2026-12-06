import { selectedTrackIdsOf } from "../state/selection";
import type {
  ExactRangeTarget,
  ProjectView,
  Selection,
  TimelineSpan,
  TrackView,
} from "../types/project";
import { trackHasSourceAudio } from "../utils/projectMedia";
import { readLocal, writeLocal } from "../utils/storage";
import { formatTimeShort } from "../utils/time";
import { makeRangeTarget, resolveSelectionRange } from "./rangeSelection";

export type BounceSource = "mix" | "selected" | "soloed";

export type ExportRangeChoices = {
  source: BounceSource;
  formats: readonly string[];
};

export const EXPORT_RANGE_DEFAULTS: Readonly<ExportRangeChoices> =
  Object.freeze({ source: "mix", formats: Object.freeze(["wav"]) });

export const EXPORT_RANGE_STORAGE_KEY = "sharecut.exportRange";

const SOURCES: readonly BounceSource[] = ["mix", "selected", "soloed"];

const BOUNCEABLE_ROLES: ReadonlySet<string> = new Set([
  "dialogue",
  "music",
  "intro",
  "outro",
  "sfx",
]);

export function readExportRangeChoices(): ExportRangeChoices {
  const raw = readLocal(EXPORT_RANGE_STORAGE_KEY);
  if (raw === null) return { ...EXPORT_RANGE_DEFAULTS };
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null)
      return { ...EXPORT_RANGE_DEFAULTS };
    const { source, formats, includeMp3 } = parsed as Record<string, unknown>;
    const selected = Array.isArray(formats)
      ? [
          ...new Set(
            formats.filter(
              (key): key is string => typeof key === "string" && key !== "",
            ),
          ),
        ]
      : includeMp3 === true
        ? ["wav", "mp3"]
        : [...EXPORT_RANGE_DEFAULTS.formats];
    return {
      source: SOURCES.includes(source as BounceSource)
        ? (source as BounceSource)
        : EXPORT_RANGE_DEFAULTS.source,
      formats: selected.length ? selected : EXPORT_RANGE_DEFAULTS.formats,
    };
  } catch {
    return { ...EXPORT_RANGE_DEFAULTS };
  }
}

export function writeExportRangeChoices(choices: ExportRangeChoices): void {
  writeLocal(
    EXPORT_RANGE_STORAGE_KEY,
    JSON.stringify({
      source: choices.source,
      formats: choices.formats,
    }),
  );
}

export type ExportScope = {
  intervals: TimelineSpan[] | null;
  trackIds: readonly string[];
};

export function exportScopeOf(
  project: ProjectView,
  selection: Selection,
): { ok: true; scope: ExportScope } | { ok: false; reason: string } {
  if (selection?.kind === "range" || selection?.kind === "transcriptRange") {
    const { targets, reason } = resolveSelectionRange(project, selection);
    const target = targets.length === 1 ? targets[0]! : null;
    if (!target)
      return { ok: false, reason: reason ?? "Choose one range to export" };
    return {
      ok: true,
      scope: { intervals: target.intervals, trackIds: target.track_ids },
    };
  }
  return {
    ok: true,
    scope: {
      intervals: null,
      trackIds:
        selection?.kind === "track" ? selectedTrackIdsOf(selection) : [],
    },
  };
}

const bounceable = (track: TrackView): boolean =>
  BOUNCEABLE_ROLES.has(track.role) && trackHasSourceAudio(track);

export function bounceTracks(
  project: ProjectView,
  scope: ExportScope,
  source: BounceSource,
  solo: Readonly<Record<string, boolean>>,
): { ok: true; trackIds: string[] } | { ok: false; reason: string } {
  const candidates = project.tracks.filter(bounceable);
  const keep = (ids: readonly string[]) =>
    candidates.filter((t) => ids.includes(t.id)).map((t) => t.id);
  if (source === "mix") {
    const audible = candidates.filter((t) => t.muted !== true).map((t) => t.id);
    return audible.length
      ? { ok: true, trackIds: audible }
      : { ok: false, reason: "Nothing audible to export." };
  }
  if (source === "selected") {
    if (!scope.trackIds.length)
      return { ok: false, reason: "Select a track first." };
    const ids = keep(scope.trackIds);
    return ids.length
      ? { ok: true, trackIds: ids }
      : { ok: false, reason: "The selected tracks have nothing audible." };
  }
  const soloed = Object.entries(solo)
    .filter(([, on]) => on)
    .map(([id]) => id);
  if (!soloed.length)
    return { ok: false, reason: "Solo one or more tracks first." };
  const ids = keep(soloed);
  return ids.length
    ? { ok: true, trackIds: ids }
    : { ok: false, reason: "The soloed tracks have nothing audible." };
}

/** `trackIds` is null only for the whole episode's full mix, where the server picks the audible tracks. */
export type BounceRequest = {
  range: ExactRangeTarget | null;
  trackIds: string[] | null;
  source: BounceSource;
  formats: readonly string[];
};

/** Tracks selected without a range export those tracks, not the full mix. */
export function sourceFor(
  scope: ExportScope,
  source: BounceSource,
): BounceSource {
  return scope.intervals === null && scope.trackIds.length && source === "mix"
    ? "selected"
    : source;
}

export function usableChoices(
  project: ProjectView,
  scope: ExportScope,
  choices: ExportRangeChoices,
  solo: Readonly<Record<string, boolean>>,
): ExportRangeChoices {
  const source = sourceFor(scope, choices.source);
  return bounceTracks(project, scope, source, solo).ok
    ? choices
    : { ...choices, source: "mix" };
}

export function bounceRequestOf(
  project: ProjectView,
  scope: ExportScope,
  choices: ExportRangeChoices,
  solo: Readonly<Record<string, boolean>>,
): { ok: true; request: BounceRequest } | { ok: false; reason: string } {
  const source = sourceFor(scope, choices.source);
  const tracks = bounceTracks(project, scope, source, solo);
  if (!tracks.ok) return tracks;
  const { formats } = choices;
  if (!formats.length) return { ok: false, reason: "Choose a format first." };
  if (scope.intervals === null) {
    return {
      ok: true,
      request: {
        range: null,
        trackIds: source === "mix" ? null : tracks.trackIds,
        source,
        formats,
      },
    };
  }
  const range = makeRangeTarget(project, scope.intervals, tracks.trackIds);
  if (!range?.clips.length)
    return { ok: false, reason: "Nothing audible in this range." };
  return {
    ok: true,
    request: { range, trackIds: tracks.trackIds, source, formats },
  };
}

export function exportRequestNow(
  project: ProjectView,
  scope: ExportScope,
  solo: Readonly<Record<string, boolean>>,
): { ok: true; request: BounceRequest } | { ok: false; reason: string } {
  return bounceRequestOf(
    project,
    scope,
    usableChoices(project, scope, readExportRangeChoices(), solo),
    solo,
  );
}

/** The `POST /api/export/bounce` body. */
type BounceBody = {
  track_ids: string[] | null;
  start_s: number | null;
  end_s: number | null;
  formats: string[];
  exact_range?: ExactRangeTarget;
};

export function bounceBody(request: BounceRequest): BounceBody {
  const formats = [...request.formats];
  if (request.range) {
    return {
      track_ids: null,
      start_s: null,
      end_s: null,
      formats,
      exact_range: request.range,
    };
  }
  return {
    track_ids: request.trackIds,
    start_s: null,
    end_s: null,
    formats,
  };
}

const SOURCE_NOUN: Readonly<Record<BounceSource, string>> = {
  mix: "full mix",
  selected: "selected tracks",
  soloed: "soloed tracks",
};

export function bounceSubject(request: BounceRequest): string {
  const noun = SOURCE_NOUN[request.source];
  if (!request.range) return `the ${noun}`;
  const start = request.range.intervals[0]!.start;
  const end = request.range.intervals.at(-1)!.end;
  return `${formatTimeShort(start)}–${formatTimeShort(end)} (${noun})`;
}

export function bounceResultCopy(request: BounceRequest): string {
  const names = request.formats.map((key) => key.toUpperCase());
  const formats =
    names.length > 1
      ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`
      : names[0];
  return `Exported ${bounceSubject(request)} as ${formats}`;
}

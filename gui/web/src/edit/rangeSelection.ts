import { selectedTrackIdsOf } from "../state/selection";
import type { RangeDraft } from "../state/types";
import type {
  ClipRow,
  ExactRangeTarget,
  ProjectView,
  Selection,
  TimelineSpan,
  TranscriptWordView,
} from "../types/project";
import { isShareProjectKey } from "../utils/can";
import { clipFadeCurves } from "../utils/fadeCurves";
import { memoByRef } from "../utils/memoByRef";
import { sourceSecOnClipToTimeline } from "../utils/timebase";
import { findTranscriptWords } from "../utils/transcript";
import { timelineEndSec } from "./pickupTarget";

export const SPAN_STEP_SEC = 0.01;

export const DRAFT_SPAN_SEC = 5;

export function clampSpan(
  span: TimelineSpan,
  endSec: number,
): TimelineSpan | null {
  if (!(endSec >= SPAN_STEP_SEC)) return null;
  const start = Math.min(Math.max(span.start, 0), endSec);
  const end = Math.min(span.end, endSec);
  if (end - start < SPAN_STEP_SEC)
    return { start: Math.max(0, endSec - DRAFT_SPAN_SEC), end: endSec };
  return { start, end };
}

export function defaultScope(
  project: ProjectView,
  selection: Selection,
): readonly string[] {
  const targeted = selectedTrackIdsOf(selection);
  return targeted.length ? targeted : project.tracks.map((t) => t.id);
}

export function seedRangeDraft(
  project: ProjectView,
  playheadSec: number,
  selection: Selection,
): RangeDraft | null {
  if (!project.tracks.length) return null;
  const span = clampSpan(
    { start: playheadSec, end: playheadSec + DRAFT_SPAN_SEC },
    timelineEndSec(project),
  );
  if (!span) return null;
  return { ...span, trackIds: defaultScope(project, selection) };
}

export function canonicalIntervals(spans: TimelineSpan[]): TimelineSpan[] {
  const ordered = spans
    .filter(
      (r) =>
        Number.isFinite(r.start) &&
        Number.isFinite(r.end) &&
        r.start >= 0 &&
        r.end > r.start,
    )
    .sort((a, b) => a.start - b.start);
  const merged: TimelineSpan[] = [];
  for (const span of ordered) {
    const last = merged.at(-1);
    if (last && span.start <= last.end) last.end = Math.max(last.end, span.end);
    else merged.push({ ...span });
  }
  return merged;
}

export function rangeClips(project: ProjectView): ClipRow[] {
  return project.tracks.flatMap((track) => {
    const clips = project.clips.tracks[track.id] ?? [];
    if (
      clips.length ||
      track.timeline_empty ||
      !track.has_source_audio ||
      !(track.duration_sec && track.duration_sec > 0)
    )
      return clips;
    return [
      {
        id: `clip_${track.id}_full`,
        track_id: track.id,
        source_id: null,
        source_duration_sec: null,
        recording_key: null,
        source_start: 0,
        source_end: track.duration_sec,
        timeline_start: 0,
        timeline_end: track.duration_sec,
        fade_in_ms: 0,
        fade_out_ms: 0,
        join_in_mode: "fade",
        mute_regions: [],
      },
    ];
  });
}

export function makeRangeTarget(
  project: ProjectView,
  spans: TimelineSpan[],
  trackIds: readonly string[],
): ExactRangeTarget | null {
  const intervals = canonicalIntervals(spans);
  const tracks = [...new Set(trackIds)].filter((id) =>
    project.tracks.some((t) => t.id === id),
  );
  if (!intervals.length || !tracks.length) return null;
  const clips = rangeClips(project)
    .filter(
      (c) =>
        tracks.includes(c.track_id) &&
        intervals.some(
          (r) => c.timeline_start < r.end && c.timeline_end > r.start,
        ),
    )
    .sort((a, b) => (a.id < b.id ? -1 : 1));
  const sent = clips.map((c) => ({
    id: c.id,
    track_id: c.track_id,
    source_id: c.source_id,
    source_start: c.source_start,
    source_end: c.source_end,
    timeline_start: c.timeline_start,
    fade_in_ms: c.fade_in_ms,
    fade_out_ms: c.fade_out_ms,
    ...clipFadeCurves(c),
    ...(c.gain_db ? { gain_db: c.gain_db } : {}),
    join_in_mode: c.join_in_mode,
    mute_regions: c.mute_regions ?? [],
  }));
  return {
    kind: "exact_range",
    intervals,
    track_ids: tracks,
    clips: sent,
    media_seals: Object.fromEntries(
      tracks.map((id) => {
        const media =
          project.tracks.find((t) => t.id === id)?.range_media_seal ?? "";
        const seals = clips.flatMap((c) =>
          c.track_id === id && c.range_seal ? [c.range_seal] : [],
        );
        // `selected_ranges` in edits/range_target.py reads it back.
        return [id, seals.length ? `${media}+${seals.join(".")}` : media];
      }),
    ),
  };
}

/** A target the server saved holds its clips whole, so its seals are of the media alone. */
function sameSeals(
  left: ExactRangeTarget["media_seals"],
  right: ExactRangeTarget["media_seals"],
): boolean {
  const ids = Object.keys(left);
  return (
    ids.length === Object.keys(right).length &&
    ids.every((id) => {
      const a = left[id]?.split("+");
      const b = right[id]?.split("+");
      if (!a || !b || a[0] !== b[0]) return false;
      return a.length !== b.length || a[1] === b[1];
    })
  );
}

export function rangeIsCurrent(
  project: ProjectView,
  target: ExactRangeTarget,
): boolean {
  const current = makeRangeTarget(project, target.intervals, target.track_ids);
  if (current === null) return false;
  return rangeTargetsEqual(current, target);
}

export function rangeTargetsEqual(
  left: ExactRangeTarget,
  right: ExactRangeTarget,
): boolean {
  const sealedFields = (range: ExactRangeTarget) => [
    range.kind,
    range.intervals.map(({ start, end }) => [start, end]),
    range.track_ids,
    range.clips.map((clip) => [
      clip.id,
      clip.track_id,
      clip.source_id,
      clip.source_start,
      clip.source_end,
      clip.timeline_start,
      clip.fade_in_ms,
      clip.fade_out_ms,
      clip.fade_in_curve ?? "linear",
      clip.fade_out_curve ?? "linear",
      clip.gain_db ?? 0,
      clip.join_in_mode,
      clip.mute_regions.map(({ start_s, end_s }) => [start_s, end_s]),
    ]),
  ];
  return (
    sameSeals(left.media_seals, right.media_seals) &&
    JSON.stringify(sealedFields(left)) === JSON.stringify(sealedFields(right))
  );
}

export const TRANSCRIPT_REFRESHING =
  "Refreshing the transcript. Try again in a moment.";

export type RangeResolution = {
  targets: ExactRangeTarget[];
  reason: string | null;
  /** The selected words are not in the project yet; they arrive with the transcript detail. */
  refreshing?: true;
};

/**
 * Stored ranges that were made from Script words of more than one speaker, each
 * with whether it waits for the words. A guest's seconds came from words the host
 * may since have moved, so they wait like a word range does. A range drawn on the
 * timeline needs no words and is not here.
 */
const fromScriptWords = new WeakMap<object, boolean>();

export function markScriptRange(
  selection: Selection,
  projectPath: string | null,
): void {
  if (selection?.kind === "range")
    fromScriptWords.set(
      selection,
      projectPath !== null && isShareProjectKey(projectPath),
    );
}

export function isScriptRange(selection: Selection): boolean {
  return selection?.kind === "range" && fromScriptWords.has(selection);
}

/** Whether `selection` is words of the Script, not a range drawn on the timeline. */
export function chosenInScript(selection: Selection): boolean {
  return selection?.kind === "transcriptRange" || isScriptRange(selection);
}

/**
 * Whether a Cut of `selection` closes the time up on every dialogue track. A Cut
 * of Script words does (D-script-cut-ripples-all-tracks); one of a range drawn on
 * the timeline leaves a gap, on every track it covers.
 */
export function cutClosesTime(selection: Selection): boolean {
  return chosenInScript(selection);
}

type RangeFragment = { start: number; end: number; placements: ClipRow[] };

const POINT_WORD_PAD_SEC = 0.001;

function pointWordFragment(
  clips: ClipRow[],
  word: TranscriptWordView,
): RangeFragment | null {
  const point = word.start;
  const forward = clips.filter(
    (clip) =>
      clip.source_start < point + POINT_WORD_PAD_SEC && clip.source_end > point,
  );
  const [clip, repeated] = forward.length
    ? forward
    : clips.filter(
        (clip) =>
          clip.source_start < point &&
          clip.source_end > point - POINT_WORD_PAD_SEC,
      );
  if (
    !clip ||
    repeated ||
    clip.timing ||
    clip.timing_steps != null ||
    (!forward.length && clip.source_end !== point) ||
    word.timeline_start == null ||
    word.timeline_end == null ||
    !(word.timeline_end > word.timeline_start)
  ) {
    return null;
  }
  const start = forward.length
    ? Math.max(clip.source_start, point)
    : Math.max(clip.source_start, point - POINT_WORD_PAD_SEC);
  const end = forward.length
    ? Math.min(clip.source_end, point + POINT_WORD_PAD_SEC)
    : point;
  if (
    Math.abs(sourceSecOnClipToTimeline(clip, start) - word.timeline_start) >
      1e-6 ||
    Math.abs(sourceSecOnClipToTimeline(clip, end) - word.timeline_end) > 1e-6
  ) {
    return null;
  }
  return { start, end, placements: [clip] };
}

type WordSelection = Extract<Selection, { kind: "transcriptRange" }>;

/** `paintPointWord` is for a selection of one word: a word with no length gets its sliver on the lane. */
function resolveWordRange(
  project: ProjectView,
  selection: WordSelection,
  paintPointWord: boolean,
): RangeResolution {
  const found = findTranscriptWords(
    project,
    selection.trackId,
    selection.startWordIndex,
    selection.endWordIndex,
    selection.sourceId,
  );
  const words = [];
  let missing = false;
  for (
    let index = selection.startWordIndex;
    index <= selection.endWordIndex;
    index++
  ) {
    const word = found.get(index);
    if (!word) missing = true;
    if (word && !word.ignored && !word.suppressed && word.mappable !== false)
      words.push(word);
  }
  if (missing && project.meta?.hydration?.transcript_words === false)
    return { targets: [], reason: TRANSCRIPT_REFRESHING, refreshing: true };
  if (!words.length)
    return { targets: [], reason: "No audible words in this selection" };
  const firstWord = words[0];
  const pointWord =
    paintPointWord &&
    firstWord?.mappable === true &&
    firstWord.start === firstWord.end
      ? firstWord
      : null;
  const sources = new Map<string | null, TimelineSpan>();
  for (const word of words) {
    const source = word.timing_target?.source_id ?? null;
    const span = sources.get(source);
    sources.set(source, {
      start: Math.min(span?.start ?? word.start, word.start),
      end: Math.max(span?.end ?? word.end, word.end),
    });
  }
  type Placement = { spans: TimelineSpan[]; tracks: string[] };
  let candidates: Placement[] = [{ spans: [], tracks: [] }];
  const fragments: RangeFragment[] = [];
  for (const [source, phrase] of sources) {
    const recordingClips = rangeClips(project).filter(
      (clip) =>
        (clip.origin_track_id ?? clip.track_id) === selection.trackId &&
        clip.source_id === source,
    );
    if (pointWord) {
      const fragment = pointWordFragment(recordingClips, pointWord);
      if (fragment) fragments.push(fragment);
      continue;
    }
    const clips = recordingClips.filter(
      (clip) =>
        clip.source_start < phrase.end && clip.source_end > phrase.start,
    );
    const edges = [
      ...new Set([
        phrase.start,
        phrase.end,
        ...clips.flatMap((clip) => [
          Math.max(phrase.start, clip.source_start),
          Math.min(phrase.end, clip.source_end),
        ]),
      ]),
    ].sort((a, b) => a - b);
    for (let index = 0; index < edges.length - 1; index++) {
      const start = edges[index]!,
        end = edges[index + 1]!;
      const placements = clips.filter(
        (clip) => clip.source_start <= start && clip.source_end >= end,
      );
      if (!placements.length) continue;
      fragments.push({ start, end, placements });
    }
  }
  if (fragments.length > 1 && fragments.some((f) => f.placements.length > 1)) {
    return {
      targets: [],
      reason:
        "Repeated split fragments cannot be paired safely. Select the intended range in the timeline.",
    };
  }
  for (const { start, end, placements } of fragments) {
    candidates = candidates.flatMap((candidate) =>
      placements.map((clip) => ({
        spans: [
          ...candidate.spans,
          {
            start: sourceSecOnClipToTimeline(clip, start),
            end: sourceSecOnClipToTimeline(clip, end),
          },
        ],
        tracks: [...new Set([...candidate.tracks, clip.track_id])],
      })),
    );
    if (candidates.length > 16)
      return {
        targets: [],
        reason:
          "Several placements overlap this phrase. Select the intended range in the timeline.",
      };
  }
  const unique = new Map<string, ExactRangeTarget>();
  for (const candidate of candidates) {
    const target = makeRangeTarget(project, candidate.spans, candidate.tracks);
    if (target) unique.set(JSON.stringify(target), target);
  }
  const targets = [...unique.values()].sort(
    (a, b) => a.intervals[0]!.start - b.intervals[0]!.start,
  );
  return {
    targets,
    reason: targets.length
      ? targets.length > 1
        ? "Choose the audible occurrence"
        : null
      : "Selected words have no audible timeline placement",
  };
}

/** A project and a selection are replaced, never changed, so all who ask about one selection share the answer. */
const wordRangesOf = memoByRef((project: ProjectView) =>
  memoByRef((selection: WordSelection) =>
    resolveWordRange(project, selection, false),
  ),
);

export function resolveSelectionRange(
  project: ProjectView,
  selection: Selection,
): RangeResolution {
  if (selection?.kind === "range") {
    if (
      fromScriptWords.get(selection) &&
      project.meta?.hydration?.transcript_words === false
    )
      return { targets: [], reason: TRANSCRIPT_REFRESHING, refreshing: true };
    return { targets: [selection.target], reason: null };
  }
  if (selection?.kind !== "transcriptRange")
    return { targets: [], reason: "Select a timeline or transcript range" };
  return wordRangesOf(project)(selection);
}

export function resolveTranscriptLaneTarget(
  project: ProjectView,
  selection: WordSelection,
): ExactRangeTarget | undefined {
  const { targets } =
    selection.startWordIndex === selection.endWordIndex
      ? resolveWordRange(project, selection, true)
      : resolveSelectionRange(project, selection);
  const target = targets.length === 1 ? targets[0] : undefined;
  return target?.track_ids.length === 1 &&
    target.track_ids[0] === selection.trackId
    ? target
    : undefined;
}

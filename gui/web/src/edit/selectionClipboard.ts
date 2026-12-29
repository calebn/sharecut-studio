import { selectedClipIdsOf } from "../state/selection";
import type { CopiedLevels } from "../types/documentCommands.generated";
import { SPLIT_MICRO_FADE_MS } from "../types/limits.generated";
import type { ClipRow, ProjectView, Selection } from "../types/project";
import { dialogueTrackIds } from "../utils/bladeTracks";
import {
  clipTimingSteps,
  clipVirtualPieces,
  pieceTimelineEnd,
  type VirtualPiece,
} from "../utils/clipTiming";
import { clipFadeCurves } from "../utils/fadeCurves";
import {
  transcriptWordRange,
  transcriptWordStretches,
} from "../utils/transcript";
import type { ClipboardExtract, ClipboardPayload } from "./clipboard";
import { copiedText } from "./copiedText";
import { muteRegionsOverlapping } from "./muteRegions";

/**
 * What `clip` plays in `[ovStart, ovEnd)`: its source span, where that starts on the
 * timeline, and the part of its timing map inside it. Mirrors the source bounds and
 * `ClipTiming.sliced` in `clips_ops.extract_clips_in_timeline_range`; null when the
 * range holds only an inserted hole.
 */
function clipOverlap(
  clip: ClipRow,
  ovStart: number,
  ovEnd: number,
): {
  sourceStart: number;
  sourceEnd: number;
  at: number;
  timing?: ClipboardExtract["timing"];
} | null {
  const played = clipVirtualPieces(clip)
    .map((piece) => ({
      piece,
      from: Math.max(ovStart, piece.tlA),
      to: Math.min(ovEnd, pieceTimelineEnd(piece)),
    }))
    .filter(({ from, to }) => to > from + EXTRACT_EPS_SEC);
  const first = played[0];
  const last = played[played.length - 1];
  if (!first || !last) {
    return null;
  }
  const sourceAt = ({ srcA, tlA, scale }: VirtualPiece, sec: number) =>
    srcA + (sec - tlA) / scale;
  const sourceStart = sourceAt(first.piece, first.from);
  const allSteps = clipTimingSteps(clip);
  const endsAt = sourceAt(last.piece, last.to);
  // Rounding must not carry the span a hair into a hole (`ClipTiming.end_on_step`).
  const sourceEnd =
    allSteps.find(({ at }) => Math.abs(at - endsAt) <= EXTRACT_EPS_SEC)?.at ??
    endsAt;
  const drift = clip.timing?.drift_ppm;
  const steps = allSteps
    .filter(
      ({ at, delta_sec }) =>
        sourceStart < at &&
        at < sourceEnd &&
        at + Math.max(0, -delta_sec) <= sourceEnd + EDGE_EPS_SEC,
    )
    .map(({ at, delta_sec }) => ({ at, delta_sec }));
  return {
    sourceStart,
    sourceEnd,
    at: first.from,
    ...(steps.length > 0 || drift
      ? { timing: { steps, ...(drift ? { drift_ppm: drift } : {}) } }
      : {}),
  };
}

/**
 * What a range end that falls inside a clip gets in an extract. There is no
 * default; each caller names the rule (`clips_ops.RangeEdgeFade` on the server).
 * `cut`: the range end is a new edge, so it gets a linear `ms` fade (clamped to
 * the piece) and a fade join, never the clip's far-edge fade; Studio Cut uses
 * it, as `move_segment` and `duplicate_segment` do. `keep`: a plain copy keeps
 * the clip's own fades and curves, as `copy_segment` does, except a crossfade's
 * whose other clip the range leaves out.
 */
export type RangeEdgeFade = { kind: "keep" } | { kind: "cut"; ms: number };

export const KEEP_CLIP_FADES: RangeEdgeFade = { kind: "keep" };
export const CUT_EDGE_FADE: RangeEdgeFade = {
  kind: "cut",
  ms: SPLIT_MICRO_FADE_MS,
};

export function edgeFadeFor(mode: "copy" | "cut"): RangeEdgeFade {
  return mode === "cut" ? CUT_EDGE_FADE : KEEP_CLIP_FADES;
}

const EDGE_EPS_SEC = 1e-6;
const EXTRACT_EPS_SEC = 1e-9;

/** Whether `right`, the clip after `left` on its lane, starts with a crossfade from it. */
function blends(
  left: ClipRow | undefined,
  right: ClipRow | undefined,
): right is ClipRow {
  return (
    left !== undefined &&
    right?.join_in_mode === "crossfade" &&
    left.fade_out_ms > 0 &&
    right.timeline_start <= left.timeline_end + EDGE_EPS_SEC
  );
}

function pieceMs(sourceStart: number, sourceEnd: number): number {
  return Math.max(0, Math.floor((sourceEnd - sourceStart) * 1000 + 1e-6));
}

/**
 * Extract relative clips in [timelineStart, timelineEnd) for paste after cut.
 * When trackIds is set, only those tracks; else all tracks with clips in range. With clipIds, only
 * those clips, and a crossfade with a clip that is left out ends as one the range leaves out.
 * Mirrors `clips_ops.extract_clips_in_timeline_range`.
 */
export function extractClipsInRange(
  project: ProjectView,
  timelineStart: number,
  timelineEnd: number,
  edgeFade: RangeEdgeFade,
  trackIds?: readonly string[],
  clipIds?: ReadonlySet<string>,
): ClipboardExtract[] {
  const tracks = project.clips?.tracks ?? {};
  const allow = trackIds && trackIds.length > 0 ? new Set(trackIds) : null;
  const left = (clip: ClipRow | undefined) =>
    clipIds !== undefined && clip !== undefined && !clipIds.has(clip.id);
  const out: ClipboardExtract[] = [];
  for (const [tid, clips] of Object.entries(tracks)) {
    if (allow && !allow.has(tid)) {
      continue;
    }
    for (const [index, clip] of (clips ?? []).entries()) {
      if (clipIds && !clipIds.has(clip.id)) continue;
      const ovStart = Math.max(timelineStart, clip.timeline_start);
      const ovEnd = Math.min(timelineEnd, clip.timeline_end);
      if (!(ovEnd > ovStart + EXTRACT_EPS_SEC)) {
        continue;
      }
      const src = clipOverlap(clip, ovStart, ovEnd);
      if (!src) {
        continue;
      }
      const cut = edgeFade.kind === "cut";
      const prev = clips?.[index - 1];
      const insideIn =
        cut && clip.timeline_start < timelineStart - EDGE_EPS_SEC;
      const cutIn =
        insideIn ||
        (blends(prev, clip) &&
          (left(prev) || timelineStart > clip.timeline_start - EDGE_EPS_SEC));
      const insideOut = cut && clip.timeline_end > timelineEnd + EDGE_EPS_SEC;
      const next = clips?.[index + 1];
      const cutOut =
        insideOut ||
        (blends(clip, next) &&
          (left(next) || timelineEnd < next.timeline_start + EDGE_EPS_SEC));
      const cutMs = cut
        ? Math.min(edgeFade.ms, pieceMs(src.sourceStart, src.sourceEnd))
        : 0;
      const { fade_in_curve, fade_out_curve } = clipFadeCurves(clip);
      out.push({
        track_id: clip.track_id,
        source_start: src.sourceStart,
        source_end: src.sourceEnd,
        relative_timeline_start: src.at - timelineStart,
        source_id: clip.source_id,
        // A crossfade the range leaves out ends in the cut's fade, never a longer one.
        fade_in_ms: insideIn
          ? cutMs
          : cutIn
            ? Math.min(clip.fade_in_ms, cutMs)
            : clip.fade_in_ms,
        fade_out_ms: insideOut
          ? cutMs
          : cutOut
            ? Math.min(clip.fade_out_ms, cutMs)
            : clip.fade_out_ms,
        ...(fade_in_curve && !cutIn ? { fade_in_curve } : {}),
        ...(fade_out_curve && !cutOut ? { fade_out_curve } : {}),
        gain_db: clip.gain_db,
        join_in_mode: cutIn ? "fade" : clip.join_in_mode,
        ...(clip.auto_reduction === false ? { auto_reduction: false } : {}),
        ...(src.timing ? { timing: src.timing } : {}),
        mute_regions: muteRegionsOverlapping(
          clip.mute_regions,
          src.sourceStart,
          src.sourceEnd,
        ),
      });
    }
  }
  return out;
}

/**
 * The volume curve of each track in `extracts`, copied from `start`, with no points where it has
 * none, so a curve drawn before the paste stays off the copy. Mirrors `copy_segment`.
 */
export function levelsOf(
  project: ProjectView,
  extracts: readonly ClipboardExtract[],
  start: number,
): CopiedLevels {
  const curves = [...new Set(extracts.map((e) => e.track_id))].map(
    (track_id) => ({
      track_id,
      points: (
        project.envelopes.find(
          (env) => env.track_id === track_id && env.parameter === "volume",
        )?.points ?? []
      ).map(({ id, time, value }) => ({ id, time, value })),
    }),
  );
  return { start, curves };
}

export function rangeTimelineSpan(
  project: ProjectView,
  trackId: string,
  startWordIndex: number,
  endWordIndex: number,
  sourceId?: string | null,
): { start: number; end: number } | null {
  const span = transcriptWordRange(
    project,
    trackId,
    startWordIndex,
    endWordIndex,
    { boundsOnly: true, sourceId },
  );
  return span && span.end > span.start ? span : null;
}

/** Why an action on one stretch of time can't take the selected words, or null. */
export function wordsApart(
  project: ProjectView,
  selection: Selection,
): string | null {
  if (selection?.kind !== "transcriptRange") return null;
  const { trackId, startWordIndex, endWordIndex, sourceId } = selection;
  const stretches = transcriptWordStretches(
    project,
    trackId,
    startWordIndex,
    endWordIndex,
    sourceId,
  );
  return stretches.length > 1
    ? "These words play in different places. Select the words of one place"
    : null;
}

/** What `spans` play, in time order, each as far from the first one's start as it is in the show. */
export function clipboardOf(
  project: ProjectView,
  spans: readonly { start: number; end: number }[],
  opts: {
    mode: "copy" | "cut";
    trackIds?: string[];
    clipIds?: ReadonlySet<string>;
    plainText?: string;
  },
): ClipboardPayload | null {
  const timelineStart = spans[0]?.start ?? 0;
  const timelineEnd = spans.at(-1)?.end ?? 0;
  if (!(timelineEnd > timelineStart)) {
    return null;
  }
  const extracts = spans.flatMap(({ start, end }) =>
    extractClipsInRange(
      project,
      start,
      end,
      edgeFadeFor(opts.mode),
      opts.trackIds,
      opts.clipIds,
    ).map((e) => ({
      ...e,
      relative_timeline_start:
        e.relative_timeline_start + start - timelineStart,
    })),
  );
  return {
    timelineStart,
    timelineEnd,
    mode: opts.mode,
    trackIds: opts.trackIds,
    plainText: opts.plainText,
    extracts,
    levels: levelsOf(project, extracts, timelineStart),
  };
}

/**
 * Build clipboard payload from current selection.
 * The speakers for transcript ranges, as Duplicate; a time range's own tracks; and the picked
 * clips alone, as far apart as they are in the show.
 */
export function payloadFromSelection(
  project: ProjectView,
  selection: Selection,
  mode: "copy" | "cut" = "copy",
): ClipboardPayload | null {
  if (!selection) {
    return null;
  }
  if (selection.kind === "clip") {
    const clipIds = new Set(selectedClipIdsOf(selection));
    const clips = Object.values(project.clips?.tracks ?? {})
      .flat()
      .filter((clip) => clipIds.has(clip.id));
    if (clips.length === 0) return null;
    const start = Math.min(...clips.map((clip) => clip.timeline_start));
    const end = Math.max(...clips.map((clip) => clip.timeline_end));
    const payload = clipboardOf(project, [{ start, end }], {
      mode,
      trackIds: [...new Set(clips.map((clip) => clip.track_id))],
      clipIds,
    });
    if (!payload || clips.length === 1) return payload;
    return {
      ...payload,
      clipSpans: clips.map((clip) => ({
        track_id: clip.track_id,
        start: clip.timeline_start - start,
        end: clip.timeline_end - start,
      })),
    };
  }
  if (selection.kind === "range") {
    const { intervals, track_ids } = selection.target;
    const payload = clipboardOf(project, intervals, {
      mode,
      trackIds: track_ids,
      plainText: copiedText(project, selection),
    });
    return payload?.extracts.length ? payload : null;
  }
  if (selection.kind === "transcriptRange") {
    if (wordsApart(project, selection)) return null;
    const span = rangeTimelineSpan(
      project,
      selection.trackId,
      selection.startWordIndex,
      selection.endWordIndex,
      selection.sourceId,
    );
    if (!span) {
      return null;
    }
    return clipboardOf(project, [span], {
      mode,
      trackIds: dialogueTrackIds(project.tracks),
      plainText: copiedText(project, selection),
    });
  }
  return null;
}

/**
 * Whether laying several copied clips over the show at `at` would take out other clips that lie
 * between them there. A paste over replaces the whole span on each of their tracks.
 */
export function replacesBetween(
  project: ProjectView,
  { clipSpans = [], timelineStart, timelineEnd }: ClipboardPayload,
  at: number,
): boolean {
  const end = at + timelineEnd - timelineStart;
  return [...new Set(clipSpans.map((span) => span.track_id))].some(
    (trackId) => {
      const spans = clipSpans
        .filter((span) => span.track_id === trackId)
        .map((span) => ({ start: at + span.start, end: at + span.end }))
        .sort((a, b) => a.start - b.start);
      const gaps = [...spans, { start: end, end }].map((span, i) => ({
        start: spans[i - 1]?.end ?? at,
        end: span.start,
      }));
      return (project.clips?.tracks[trackId] ?? []).some((clip) =>
        gaps.some(
          (gap) =>
            Math.min(gap.end, clip.timeline_end) -
              Math.max(gap.start, clip.timeline_start) >
            EDGE_EPS_SEC,
        ),
      );
    },
  );
}

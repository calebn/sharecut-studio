import type {
  PendingRecordTarget,
  PendingRecordWire,
  SourceSpan,
} from "../state/stageSlice";
import type { ProjectView, Selection } from "../types/project";
import { transcriptSpanText } from "../utils/transcript";
import { closeSpaces } from "../utils/wordSpacing";
import type { EditSpan } from "./editSelection";

/** The longest line shown under the Session target chip; a longer selection is cut and ends with the ellipsis. */
export const SCRIPT_MAX_CHARS = 140;

// The server refuses a replace that ends past the timeline by more than this.
const TIMELINE_EPSILON = 1e-3;

/** The end of the last clip on the timeline, or undefined for an empty one. */
export function lastClipEndSec(
  project: ProjectView | null,
): number | undefined {
  let end: number | undefined;
  for (const clips of Object.values(project?.clips.tracks ?? {})) {
    for (const clip of clips) {
      end = Math.max(end ?? 0, clip.timeline_end);
    }
  }
  return end;
}

export function timelineEndSec(project: ProjectView): number {
  return project.timeline_duration_sec ?? lastClipEndSec(project) ?? 0;
}

export function replaceableSpan(
  span: EditSpan | null,
  project: ProjectView | null,
): EditSpan | null {
  if (!span || !project) return null;
  const timelineEnd = timelineEndSec(project);
  return span.end > span.start &&
    span.trackIds.length > 0 &&
    span.end <= timelineEnd + TIMELINE_EPSILON
    ? span
    : null;
}

const toMs = (sec: number) => Math.round(sec * 1000);

export function sourceMapOf(
  project: ProjectView,
  fromSec: number,
  toSec: number,
  trackIds: readonly string[],
): SourceSpan[] {
  const lo = toMs(fromSec);
  const hi = toMs(toSec);
  const spans: SourceSpan[] = [];
  for (const trackId of [...trackIds].sort()) {
    for (const clip of project.clips.tracks[trackId] ?? []) {
      const clipLo = toMs(clip.timeline_start);
      const clipHi = toMs(clip.timeline_end);
      const overlaps =
        lo === hi ? clipLo <= lo && lo <= clipHi : clipLo < hi && clipHi > lo;
      if (!overlaps) continue;
      const tlLo = Math.max(clipLo, lo);
      const tlHi = Math.min(clipHi, hi);
      const srcLo = toMs(clip.source_start) + (tlLo - clipLo);
      spans.push({
        track_id: trackId,
        source_id: clip.source_id ?? null,
        src_lo_ms: srcLo,
        src_hi_ms: srcLo + (tlHi - tlLo),
        tl_lo_ms: tlLo,
        tl_hi_ms: tlHi,
      });
    }
  }
  spans.sort(
    (a, b) =>
      a.track_id.localeCompare(b.track_id) ||
      a.tl_lo_ms - b.tl_lo_ms ||
      a.src_lo_ms - b.src_lo_ms,
  );
  const merged: SourceSpan[] = [];
  for (const span of spans) {
    const last = merged[merged.length - 1];
    if (
      last &&
      last.track_id === span.track_id &&
      last.source_id === span.source_id &&
      last.tl_hi_ms === span.tl_lo_ms &&
      last.src_hi_ms === span.src_lo_ms
    ) {
      last.tl_hi_ms = span.tl_hi_ms;
      last.src_hi_ms = span.src_hi_ms;
    } else {
      merged.push({ ...span });
    }
  }
  return merged;
}

export function insertTargetOf(
  atSec: number,
  project: ProjectView | null,
): Extract<PendingRecordTarget, { kind: "insert" }> {
  return project
    ? {
        kind: "insert",
        at_sec: atSec,
        source_map: sourceMapOf(
          project,
          atSec,
          atSec,
          Object.keys(project.clips.tracks),
        ),
      }
    : { kind: "insert", at_sec: atSec };
}

export function replaceTargetOf(
  span: EditSpan,
  script?: string,
  project?: ProjectView | null,
): Extract<PendingRecordTarget, { kind: "replace" }> {
  return {
    kind: "replace",
    from_sec: span.start,
    to_sec: span.end,
    track_ids: [...span.trackIds],
    ...(script ? { script } : {}),
    ...(project
      ? {
          source_map: sourceMapOf(project, span.start, span.end, span.trackIds),
        }
      : {}),
  };
}

/** The selected words as the line a speaker reads, '…like this…'; null unless words are selected. */
export function scriptOf(
  selection: Selection,
  project: ProjectView | null,
): string | undefined {
  if (selection?.kind !== "transcriptRange") return undefined;
  const spaced = transcriptSpanText(
    project,
    selection.trackId,
    selection.startWordIndex,
    selection.endWordIndex,
    selection.sourceId,
  )?.trim();
  if (!spaced) return undefined;
  const text = closeSpaces(spaced);
  const line =
    text.length > SCRIPT_MAX_CHARS
      ? text.slice(0, SCRIPT_MAX_CHARS).trimEnd()
      : text;
  return `…${line}…`;
}

export type ResolvedTarget =
  { kind: "ok"; wire: PendingRecordWire } | { kind: "gone" };

function sameSourceMap(a: readonly SourceSpan[], b: readonly SourceSpan[]) {
  return (
    a.length === b.length &&
    a.every((span, i) => {
      const other = b[i]!;
      return (
        span.track_id === other.track_id &&
        span.source_id === other.source_id &&
        span.src_lo_ms === other.src_lo_ms &&
        span.src_hi_ms === other.src_hi_ms &&
        span.tl_lo_ms === other.tl_lo_ms &&
        span.tl_hi_ms === other.tl_hi_ms
      );
    })
  );
}

export function resolveParkedTarget(
  target: PendingRecordTarget,
  project: ProjectView | null,
): ResolvedTarget {
  if (target.kind === "start" || target.kind === "end") {
    return { kind: "ok", wire: target };
  }
  if (target.kind === "replace") {
    const span = replaceableSpan(
      {
        start: target.from_sec,
        end: target.to_sec,
        trackIds: target.track_ids,
      },
      project,
    );
    if (
      !span ||
      !project ||
      (target.source_map &&
        !sameSourceMap(
          target.source_map,
          sourceMapOf(
            project,
            target.from_sec,
            target.to_sec,
            target.track_ids,
          ),
        ))
    ) {
      return { kind: "gone" };
    }
    return {
      kind: "ok",
      wire: {
        kind: "replace",
        from_sec: target.from_sec,
        to_sec: target.to_sec,
        track_ids: [...target.track_ids],
      },
    };
  }
  if (
    target.source_map &&
    (!project ||
      !sameSourceMap(
        target.source_map,
        sourceMapOf(
          project,
          target.at_sec,
          target.at_sec,
          Object.keys(project.clips.tracks),
        ),
      ))
  ) {
    return { kind: "gone" };
  }
  return { kind: "ok", wire: { kind: "insert", at_sec: target.at_sec } };
}

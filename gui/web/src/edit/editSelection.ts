import { selectedClipIdsOf } from "../state/selection";
import type {
  PendingEditView,
  ProjectView,
  Selection,
  TimelineSpan,
} from "../types/project";
import { isRemovalRecord } from "../utils/appliedRecords";
import { pendingCutsAudio, pendingOffersCut } from "../utils/pendingOffersCut";
import { transcriptWordStretches } from "../utils/transcript";
import { appliedMuteTimelineSpan } from "./appliedMute";
import { roomToneGaps } from "./roomToneGaps";
import {
  type CutSeam,
  cutSeamsWithin,
  keepPlanForSeams,
  seamById,
} from "./seam";
import { rangeTimelineSpan } from "./selectionClipboard";

export type EditKind =
  | "playhead"
  | "words"
  | "range"
  | "clip"
  | "seam"
  | "appliedMute"
  | "suggestion"
  | "chapter"
  | "social"
  | "comment"
  | "track"
  | "envelope"
  | "envelopePoint"
  | "bleed"
  | "shot"
  | "overlay";

export type PendingSuggestedAction = NonNullable<
  PendingEditView["suggested_action"]
> | null;

export type WordsKeep = "restore" | { readonly disabled: string } | null;

/** `readOnly` is a Viewer or Commenter guest. */
export type EditRole = "host" | "editor" | "readOnly";

/** `trackIds` is empty for a span that belongs to the whole session. */
export type EditSpan = TimelineSpan & { readonly trackIds: readonly string[] };

/** What the Action bar needs to know about a selection. Every field is defined for every kind. */
export interface EditFacts {
  readonly kind: EditKind;
  /** Clips, tracks or words held; 1 for any other object, 0 for the playhead. */
  readonly count: number;
  readonly span: EditSpan | null;
  readonly holdsCut: boolean;
  readonly keep: WordsKeep;
  /** A room-tone fill would cover time between clips in this range. */
  readonly hasGap: boolean;
  /** The pending edit's table default, which names the suggestion's primary verb. */
  readonly suggestedAction: PendingSuggestedAction;
  readonly pendingOffersCut: boolean;
  readonly pendingCutsAudio: boolean;
  readonly exactRange: boolean;
  readonly pendingSplit: boolean;
  readonly commentResolved: boolean;
  /** A social clip the host already approved, so Approve has nothing left to do. */
  readonly socialApproved: boolean;
  /** A shot the director cut that nobody has looked at yet. */
  readonly shotUnreviewed: boolean;
  readonly clipboardHasAudio: boolean;
  readonly tappedWord: boolean;
  readonly role: EditRole;
}

export function selectionKind(selection: Selection): EditKind {
  if (selection === null) return "playhead";
  switch (selection.kind) {
    case "transcriptRange":
      return "words";
    case "range":
      return "range";
    case "clip":
      return "clip";
    case "seam":
      return "seam";
    case "appliedMute":
      return "appliedMute";
    case "pending":
      return "suggestion";
    case "chapter":
      return "chapter";
    case "social":
      return "social";
    case "comment":
      return "comment";
    case "track":
      return "track";
    case "envelope":
      return "envelope";
    case "envelopePoint":
      return "envelopePoint";
    case "bleedAttenuation":
      return "bleed";
    case "shot":
      return "shot";
    case "overlay":
      return "overlay";
    default: {
      const unhandled: never = selection;
      return unhandled;
    }
  }
}

function hull(
  spans: readonly TimelineSpan[],
  trackIds: readonly string[],
): EditSpan | null {
  if (!spans.length) return null;
  return {
    start: Math.min(...spans.map((span) => span.start)),
    end: Math.max(...spans.map((span) => span.end)),
    trackIds,
  };
}

/** The timeline time a selection covers, or null for a kind with no single footprint (playhead, track, envelope point, bleed region). */
export function selectionSpan(
  selection: Selection,
  project: ProjectView,
): EditSpan | null {
  if (selection === null) return null;
  switch (selection.kind) {
    case "transcriptRange": {
      const span = rangeTimelineSpan(
        project,
        selection.trackId,
        selection.startWordIndex,
        selection.endWordIndex,
        selection.sourceId,
      );
      return span
        ? { start: span.start, end: span.end, trackIds: [selection.trackId] }
        : null;
    }
    case "range":
      return hull(selection.target.intervals, selection.target.track_ids);
    case "clip": {
      const ids = new Set(selectedClipIdsOf(selection));
      const clips = Object.values(project.clips.tracks)
        .flat()
        .filter((clip) => ids.has(clip.id));
      return hull(
        clips.map((clip) => ({
          start: clip.timeline_start,
          end: clip.timeline_end,
        })),
        [...new Set(clips.map((clip) => clip.track_id))],
      );
    }
    case "seam": {
      const seam = seamById(project, selection.id);
      return seam
        ? { start: seam.joinSec, end: seam.joinSec, trackIds: [seam.trackId] }
        : null;
    }
    case "appliedMute": {
      const record = project.applied_edits.records.find(
        (entry) => entry.id === selection.id,
      );
      if (!record) return null;
      const span = appliedMuteTimelineSpan(
        record,
        selection.trackId,
        project.clips.tracks[selection.trackId] ?? [],
      );
      if (!span) return null;
      return {
        start: span.start,
        end: span.end,
        trackIds: record.track_ids.length
          ? record.track_ids
          : [selection.trackId],
      };
    }
    case "pending": {
      const edit = project.pending_edits.find(
        (entry) => entry.id === selection.id,
      );
      if (edit?.timeline_start == null || edit.timeline_end == null)
        return null;
      return {
        start: edit.timeline_start,
        end: edit.timeline_end,
        trackIds: edit.track_ids ?? [edit.track_id],
      };
    }
    case "shot": {
      const shot = project.video?.shots.find(
        (entry) => entry.id === selection.id,
      );
      return shot ? { start: shot.start, end: shot.end, trackIds: [] } : null;
    }
    case "overlay": {
      const overlay = project.video?.overlays.find(
        (entry) => entry.id === selection.id,
      );
      return overlay
        ? { start: overlay.start, end: overlay.end, trackIds: [] }
        : null;
    }
    case "chapter":
      return { start: selection.time, end: selection.time, trackIds: [] };
    case "social": {
      const clip = project.social_clips.find(
        (entry) => entry.id === selection.id,
      );
      return clip
        ? { start: clip.start, end: clip.end, trackIds: [clip.track_id] }
        : null;
    }
    case "comment": {
      const comment = project.comments.find(
        (entry) => entry.id === selection.id,
      );
      return comment
        ? {
            start: comment.timeline_start,
            end: comment.timeline_end ?? comment.timeline_start,
            trackIds: comment.track_ids,
          }
        : null;
    }
    case "track":
    case "envelope":
    case "envelopePoint":
    case "bleedAttenuation":
      return null;
    default: {
      const unhandled: never = selection;
      return unhandled;
    }
  }
}

export function selectionStartSec(
  selection: Selection,
  project: ProjectView,
): number | null {
  if (selection?.kind === "pending") {
    const edit = project.pending_edits.find((e) => e.id === selection.id);
    return edit?.timeline_start ?? null;
  }
  return selectionSpan(selection, project)?.start ?? null;
}

export function selectionRevealSpan(
  selection: Selection,
  project: ProjectView,
): { start: number; end: number } | null {
  const span = selectionSpan(selection, project);
  if (span) return span;
  const start = selectionStartSec(selection, project);
  return start === null ? null : { start, end: start };
}

export function selectionLaneId(
  selection: Selection,
  project: ProjectView,
): string | null {
  if (selection === null) return null;
  if (selection.kind === "range") return selection.target.track_ids[0] ?? null;
  if ("trackId" in selection) return selection.trackId;
  return selectionSpan(selection, project)?.trackIds[0] ?? null;
}

function overlapsAppliedCut(span: EditSpan, project: ProjectView): boolean {
  return project.applied_edits.records.some(
    (record) =>
      isRemovalRecord(record) &&
      record.timeline_start != null &&
      record.timeline_end != null &&
      record.timeline_start < span.end &&
      record.timeline_end > span.start &&
      (record.track_ids.length === 0 ||
        span.trackIds.some((id) => record.track_ids.includes(id))),
  );
}

export function cutSeamsInWords(
  selection: Extract<Selection, { kind: "transcriptRange" }>,
  project: ProjectView,
): CutSeam[] {
  const sourceId = selection.sourceId ?? null;
  const stretches = transcriptWordStretches(
    project,
    selection.trackId,
    selection.startWordIndex,
    selection.endWordIndex,
    sourceId,
  );
  const rows = new Map(
    (project.edit_boundaries ?? []).map((row) => [row.id, row]),
  );
  const seams = stretches.flatMap(({ start, end }) =>
    cutSeamsWithin(project, selection.trackId, start, end),
  );
  return seams.filter(
    (seam) =>
      rows
        .get(seam.id)
        ?.cutaway_word_ids.some(
          (word) =>
            word.track_id === selection.trackId &&
            (word.source_id ?? null) === sourceId,
        ) ?? false,
  );
}

function wordsKeepOf(
  selection: Extract<Selection, { kind: "transcriptRange" }>,
  project: ProjectView,
  role: EditRole,
  canApply: boolean,
): WordsKeep {
  if (role === "readOnly" || !canApply) return null;
  const seams = cutSeamsInWords(selection, project).filter(
    (seam) => seam.records.length > 0,
  );
  if (seams.length === 0) return null;
  const plan = keepPlanForSeams(seams, role === "host" ? "host" : "guest");
  return plan.kind === "restore" ? "restore" : { disabled: plan.reason };
}

function holdsCutOf(
  selection: Selection,
  kind: EditKind,
  span: EditSpan | null,
  project: ProjectView,
  keep: WordsKeep,
): boolean {
  if (selection?.kind === "seam")
    return seamById(project, selection.id)?.kind === "cut";
  if (selection?.kind === "transcriptRange") return keep !== null;
  return kind === "range" && span !== null && overlapsAppliedCut(span, project);
}

function countOf(selection: Selection): number {
  if (selection === null) return 0;
  switch (selection.kind) {
    case "clip":
      return selectedClipIdsOf(selection).length;
    case "track":
      return (selection.trackIds ?? [selection.trackId]).length;
    case "transcriptRange":
      return Math.abs(selection.endWordIndex - selection.startWordIndex) + 1;
    default:
      return 1;
  }
}

/** Pure: reads nothing but its arguments. Callers memoize on `(selection, project)`. */
export function editFacts(
  selection: Selection,
  project: ProjectView,
  ctx: {
    readonly role: EditRole;
    readonly clipboardHasAudio: boolean;
    readonly tappedWord: boolean;
    readonly canApply: boolean;
  },
): EditFacts {
  const kind = selectionKind(selection);
  const span = selectionSpan(selection, project);
  const range = selection?.kind === "range" ? selection.target : null;
  const pending =
    selection?.kind === "pending"
      ? (project.pending_edits.find((edit) => edit.id === selection.id) ?? null)
      : null;
  const keep =
    selection?.kind === "transcriptRange"
      ? wordsKeepOf(selection, project, ctx.role, ctx.canApply)
      : null;
  return {
    kind,
    count: countOf(selection),
    span,
    holdsCut: holdsCutOf(selection, kind, span, project, keep),
    keep,
    hasGap: range !== null && roomToneGaps(project, range).length > 0,
    suggestedAction: pending?.suggested_action ?? null,
    pendingOffersCut: pending !== null && pendingOffersCut(pending),
    pendingCutsAudio: pending !== null && pendingCutsAudio(pending),
    exactRange: pending?.exact_range != null,
    pendingSplit: pending?.type === "split",
    commentResolved:
      selection?.kind === "comment" &&
      (project.comments.find((comment) => comment.id === selection.id)
        ?.resolved ??
        false),
    socialApproved:
      selection?.kind === "social" &&
      (project.social_clips.find((clip) => clip.id === selection.id)
        ?.approved ??
        false),
    shotUnreviewed:
      selection?.kind === "shot" &&
      (project.video?.shots.some(
        ({ id, source, reviewed }) =>
          id === selection.id && source === "auto" && !reviewed,
      ) ??
        false),
    clipboardHasAudio: ctx.clipboardHasAudio,
    tappedWord: ctx.tappedWord,
    role: ctx.role,
  };
}

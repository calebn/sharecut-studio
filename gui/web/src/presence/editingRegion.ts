import type { ProjectView, Selection } from "../types/project";
import type { PresenceEditingRegion } from "../types/session";
import { transcriptWordRange } from "../utils/transcript";

export const BEING_EDITED_LABEL = "Being edited";

/**
 * Derive a host's active edit region for live unpinned review guests, or null
 * when the current selection does not name an editable time span.
 */
export function selectionToEditingRegion(
  sel: Selection,
  project: ProjectView | null | undefined,
): PresenceEditingRegion | null {
  if (!sel || !project) return null;
  if (sel.kind === "range") {
    const intervals = sel.target.intervals;
    if (intervals.length === 0) return null;
    const start = Math.min(...intervals.map((i) => i.start));
    const end = Math.max(...intervals.map((i) => i.end));
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
      return null;
    }
    const trackId =
      sel.target.track_ids.length === 1
        ? (sel.target.track_ids[0] ?? null)
        : null;
    return {
      start_sec: start,
      end_sec: end,
      track_id: trackId,
      label: BEING_EDITED_LABEL,
    };
  }
  if (sel.kind === "clip") {
    const clips = project.clips.tracks[sel.trackId] ?? [];
    const clip = clips.find((c) => c.id === sel.id);
    if (!clip) return null;
    return {
      start_sec: clip.timeline_start,
      end_sec: clip.timeline_end,
      track_id: sel.trackId,
      label: BEING_EDITED_LABEL,
    };
  }
  if (sel.kind === "pending") {
    const edit = project.pending_edits.find((e) => e.id === sel.id);
    if (!edit || edit.timeline_start === null || edit.timeline_end === null) {
      return null;
    }
    return {
      start_sec: Math.min(edit.timeline_start, edit.timeline_end),
      end_sec: Math.max(edit.timeline_start, edit.timeline_end),
      track_id: sel.trackId,
      label: BEING_EDITED_LABEL,
    };
  }
  if (sel.kind === "seam") {
    const boundary = project.edit_boundaries?.find((row) => row.id === sel.id);
    if (!boundary) return null;
    const left = (project.clips.tracks[boundary.track_id] ?? []).find(
      (c) => c.id === boundary.left_clip_id,
    );
    const t = left ? left.timeline_end : boundary.timeline_join_sec;
    if (!Number.isFinite(t)) return null;
    return {
      start_sec: t,
      end_sec: t,
      track_id: sel.trackId,
      label: BEING_EDITED_LABEL,
    };
  }
  if (sel.kind === "transcriptRange") {
    const range = transcriptWordRange(
      project,
      sel.trackId,
      sel.startWordIndex,
      sel.endWordIndex,
      { boundsOnly: true, sourceId: sel.sourceId ?? null },
    );
    if (!range) return null;
    return {
      start_sec: range.start,
      end_sec: range.end,
      track_id: sel.trackId,
      label: BEING_EDITED_LABEL,
    };
  }
  return null;
}

import { seamIdOf } from "../edit/seam";
import { BEING_EDITED_LABEL } from "../presence/editingRegion";
import { isObservingClient } from "../presence/followSync";
import type {
  PresenceEditingRegionBox,
  PresenceSelection,
} from "../system/Presence";
import type { ProjectView } from "../types/project";
import type { SessionClient, SessionSelection } from "../types/session";
import { sortedVolumePoints } from "../utils/envelopes";
import { transcriptWordRange } from "../utils/transcript";

/** Narrowest remote span (px): a clip or a one-word transcript selection stays visible at any zoom. */
export const SPAN_MIN_PX = 2;
/** Width of a remote pending or seam point selection (px). */
export const POINT_PX = 2;
/** Width of a remote envelope-point selection (px). */
export const ENVELOPE_POINT_PX = 5;

/** The parts of the project a selection is drawn from: the host re-derives selections only when one of these changes. */
export type PresenceProject = Pick<
  ProjectView,
  "tracks" | "clips" | "envelopes" | "transcript"
>;

type Span = { laneId: string; start: number; end: number; minPx: number };

function clipSpan(project: PresenceProject, id: string): Span | null {
  for (const [trackId, clips] of Object.entries(project.clips.tracks)) {
    const clip = clips.find((c) => c.id === id);
    if (clip) {
      return {
        laneId: trackId,
        start: clip.timeline_start,
        end: clip.timeline_end,
        minPx: SPAN_MIN_PX,
      };
    }
  }
  return null;
}

function seamSpan(
  project: PresenceProject,
  trackId: string,
  id: string,
): Span | null {
  const lane = [...(project.clips.tracks[trackId] ?? [])].sort(
    (a, b) => a.timeline_start - b.timeline_start,
  );
  for (let i = 0; i + 1 < lane.length; i += 1) {
    const left = lane[i];
    const right = lane[i + 1];
    if (left === undefined || right === undefined) continue;
    if (seamIdOf(left, right) === id) {
      return {
        laneId: trackId,
        start: left.timeline_end,
        end: left.timeline_end,
        minPx: POINT_PX,
      };
    }
  }
  return null;
}

function transcriptSpan(
  project: PresenceProject,
  sel: SessionSelection,
): Span | null {
  if (
    (sel.kind !== "transcriptWord" && sel.kind !== "transcriptRange") ||
    !sel.track_id ||
    sel.word_index == null
  ) {
    return null;
  }
  const range = transcriptWordRange(
    project,
    sel.track_id,
    sel.word_index,
    sel.kind === "transcriptRange"
      ? (sel.word_end ?? sel.word_index)
      : sel.word_index,
    { boundsOnly: true, sourceId: sel.source_id ?? null },
  );
  if (!range) return null;
  return {
    laneId: sel.track_id,
    start: range.start,
    end: range.end,
    minPx: SPAN_MIN_PX,
  };
}

function selectionSpan(project: PresenceProject, sel: SessionSelection) {
  if (sel.kind === "clip" && sel.id) return clipSpan(project, sel.id);
  if (sel.kind === "seam" && sel.id && sel.track_id) {
    return seamSpan(project, sel.track_id, sel.id);
  }
  if (sel.kind === "pending" && sel.track_id && sel.time != null) {
    return {
      laneId: sel.track_id,
      start: sel.time,
      end: sel.time,
      minPx: POINT_PX,
    };
  }
  if (sel.kind === "envelopePoint" && sel.track_id && sel.id) {
    const point = sortedVolumePoints(project.envelopes, sel.track_id).find(
      (item) => item.id === sel.id,
    );
    if (!point) return null;
    return {
      laneId: sel.track_id,
      start: point.time,
      end: point.time,
      minPx: ENVELOPE_POINT_PX,
    };
  }
  return transcriptSpan(project, sel);
}

/**
 * What each remote client has selected, as System/Presence draws it. Every
 * span is at least its legacy width in px at this zoom (a point has none of
 * its own), so the leaf, which draws nothing for an empty span, still shows
 * it. A selection whose track or clip is gone is left out. Rebuild on zoom:
 * the minimum is a px width turned into seconds.
 */
export function presenceSelections(
  clients: readonly SessionClient[],
  project: PresenceProject | null,
  pxPerSecond: number,
): PresenceSelection[] {
  if (project === null || !(pxPerSecond > 0)) return [];
  const out: PresenceSelection[] = [];
  for (const client of clients) {
    const sel = client.meta?.selection;
    if (!sel) continue;
    const span = selectionSpan(project, sel);
    if (span === null || !project.tracks.some((t) => t.id === span.laneId)) {
      continue;
    }
    out.push({
      id: client.client_id,
      personId: client.client_id,
      laneId: span.laneId,
      start: span.start,
      end: Math.max(span.end, span.start + span.minPx / pxPerSecond),
      colorIndex: client.meta?.color_index ?? 0,
    });
  }
  return out;
}

/** Active edit bands reported by live host/collaborators, scaled to stay visible on seams. */
export function presenceEditingRegions(
  clients: readonly SessionClient[],
  project: Pick<ProjectView, "tracks"> | null,
  pxPerSecond: number,
): PresenceEditingRegionBox[] {
  if (project === null || !(pxPerSecond > 0) || project.tracks.length === 0) {
    return [];
  }
  const out: PresenceEditingRegionBox[] = [];
  for (const client of clients) {
    if (isObservingClient(client)) continue;
    const region = client.meta?.editing;
    if (!region) continue;
    const { start_sec: start, end_sec: end } = region;
    if (
      !Number.isFinite(start) ||
      !Number.isFinite(end) ||
      end < start ||
      start < 0
    ) {
      continue;
    }
    const trackId = region.track_id ?? null;
    if (trackId !== null && !project.tracks.some((t) => t.id === trackId)) {
      continue;
    }
    out.push({
      id: `${client.client_id}:editing`,
      personId: client.client_id,
      laneId: trackId,
      start,
      end: Math.max(end, start + POINT_PX / pxPerSecond),
      colorIndex: client.meta?.color_index ?? 0,
      label: region.label?.trim() || BEING_EDITED_LABEL,
    });
  }
  return out;
}

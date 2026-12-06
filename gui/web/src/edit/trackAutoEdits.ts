import type {
  AppliedEditRecord,
  ProjectView,
  Selection,
} from "../types/project";
import {
  isRemovalRecord,
  isRestorableMuteRecord,
  sourcePairFor,
} from "../utils/appliedRecords";
import { relativeTime } from "../utils/relativeTime";
import { formatRulerTime } from "../utils/time";
import { appliedMuteRestorePlan } from "./appliedMute";
import {
  GUEST_HISTORY_ONLY,
  keepPlan,
  seamsOnTrack,
  UNDO_IN_HISTORY,
} from "./seam";

export const TRACK_AUTO_EDIT_OPERATIONS: ReadonlySet<string> = new Set([
  "balance_levels",
  "fill_gate_holes",
  "extract_room_tone_beds",
]);

export type TrackAutoEditRestorePlan =
  | { kind: "restore"; id: string; trackCount: number }
  | {
      kind: "disabled";
      state: "blocked" | "history_only";
      reason: string;
      openHistory: boolean;
    };

export function isTrackAutoEditRecord(record: AppliedEditRecord): boolean {
  return TRACK_AUTO_EDIT_OPERATIONS.has(record.operation);
}

/** Records for track-wide automatic edits affecting `trackId`, most recent first. */
export function trackAutoEditRecords(
  records: readonly AppliedEditRecord[],
  trackId: string,
): AppliedEditRecord[] {
  const matching = records.filter(
    (record) =>
      isTrackAutoEditRecord(record) && record.track_ids.includes(trackId),
  );
  return matching.reverse();
}

export function trackAutoEditRestorePlan(
  record: AppliedEditRecord,
  actor: "host" | "guest",
): TrackAutoEditRestorePlan {
  if (record.restore?.state === "blocked") {
    return {
      kind: "disabled",
      state: "blocked",
      reason: record.restore.message,
      openHistory: false,
    };
  }
  if (record.restore?.state === "history_only") {
    return {
      kind: "disabled",
      state: "history_only",
      reason: actor === "guest" ? GUEST_HISTORY_ONLY : UNDO_IN_HISTORY,
      openHistory: actor === "host",
    };
  }
  return {
    kind: "restore",
    id: record.id,
    trackCount: Math.max(1, record.track_ids.length),
  };
}

function formatSpan(start: number, end: number): string {
  return `${formatRulerTime(start, 0.1)} – ${formatRulerTime(end, 0.1)}`;
}

/** Plain secondary line for a track-wide automatic edit record (time, span if present, scope). */
export function trackAutoEditDetail(
  record: AppliedEditRecord,
  trackId: string,
  trackLabelById?: ReadonlyMap<string, string>,
  now: Date = new Date(),
): string | null {
  const parts: string[] = [];
  const age = relativeTime(record.applied_at, now);
  if (age) parts.push(age);
  if (record.timeline_start != null && record.timeline_end != null) {
    parts.push(formatSpan(record.timeline_start, record.timeline_end));
  } else {
    const srcPair = sourcePairFor(record, trackId);
    if (srcPair) parts.push(formatSpan(srcPair[0], srcPair[1]));
  }
  if (record.track_ids.length > 1) {
    const names = record.track_ids
      .map((id) => trackLabelById?.get(id) ?? id)
      .join(", ");
    parts.push(names);
  }
  return parts.length > 0 ? parts.join(" · ") : null;
}

/** First track in `project.tracks` with a restorable track-wide automatic edit, or null. */
export function firstRestorableTrackAutoEditTrackId(
  project: Pick<ProjectView, "applied_edits" | "tracks"> | null | undefined,
): string | null {
  if (!project) return null;
  for (const track of project.tracks) {
    const hasReady = trackAutoEditRecords(
      project.applied_edits.records,
      track.id,
    ).some((record) => record.restore?.state === "ready");
    if (hasReady) return track.id;
  }
  return null;
}

export function primaryTrackAutoEditSelection(
  project: Pick<ProjectView, "applied_edits" | "tracks"> | null | undefined,
): Selection {
  const trackId = firstRestorableTrackAutoEditTrackId(project);
  return trackId ? { kind: "track", trackId } : null;
}

/** Primary applicable Restore selection across track auto-edits, applied mutes, and cut seams. */
export function primaryAutoEditSelection(
  project: ProjectView | null | undefined,
): Selection {
  if (!project) return null;
  const trackSel = primaryTrackAutoEditSelection(project);
  if (trackSel) return trackSel;

  const trackIds = new Set(project.tracks.map((track) => track.id));
  for (const record of [...project.applied_edits.records].reverse()) {
    if (!isRestorableMuteRecord(record)) continue;
    if (appliedMuteRestorePlan(record, "host").kind !== "restore") continue;
    const trackId = record.track_ids.find((id) => trackIds.has(id));
    if (trackId) {
      return { kind: "appliedMute", id: record.id, trackId };
    }
  }

  for (const track of project.tracks) {
    for (const seam of seamsOnTrack(project, track.id)) {
      if (seam.kind === "cut" && keepPlan(seam, "host").kind === "restore") {
        return { kind: "seam", id: seam.id, trackId: track.id };
      }
    }
  }

  for (const record of [...project.applied_edits.records].reverse()) {
    if (!isRemovalRecord(record) || record.restore?.state !== "ready") continue;
    const trackId = record.track_ids.find((id) => trackIds.has(id));
    if (trackId) {
      const seam = seamsOnTrack(project, trackId).find(
        (candidate) => candidate.kind === "cut",
      );
      if (seam) return { kind: "seam", id: seam.id, trackId };
    }
  }

  return null;
}

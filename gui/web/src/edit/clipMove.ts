import {
  magnetSec,
  magnetSecWithExtras,
  uniqueTicks,
} from "../timeline/snapOverlay";
import type { ClipRow, HistoryEntryId, TrackView } from "../types/project";
import { EMPTY_ARR, EMPTY_OBJ, EMPTY_SET } from "../utils/empty";
import { originTrackId, sourceSecOnClipToTimeline } from "../utils/timebase";

export type ClipMoveItem = {
  clip_id: string;
  timeline_start: number;
  track_id: string;
};

/** A drag of clips, with the view that it began in. */
export type ClipMoveGesture = {
  anchorId: string;
  movingIds: string[];
  clips: readonly ClipRow[];
  trackIds: string[];
  /** The step of History that `clips` is at. */
  headId: HistoryEntryId | null;
  /** Lane the last preview showed; the drop commits there. */
  destTrackId?: string;
  /** Per-gesture clip index and sorted clip-edge ticks, invalidated if `clips`/`movingIds` change. */
  clipById?: ReadonlyMap<string, ClipRow>;
  clipByIdClips?: readonly ClipRow[];
  snapTicks?: number[];
  snapTicksClips?: readonly ClipRow[];
  snapTicksMovingIds?: readonly string[];
};

export type ClipMovePointerInfo = {
  deltaSec: number;
  clientX: number;
  clientY: number;
  extraTicks: number[];
  altKey: boolean;
};

export type ClipSelectMods = {
  shift: boolean;
  mod: boolean;
};

export function allClipsFromTracks(
  tracks: Record<string, ClipRow[]>,
): ClipRow[] {
  const out: ClipRow[] = [];
  for (const list of Object.values(tracks)) {
    out.push(...list);
  }
  return out;
}

export function clipDurationSec(clip: ClipRow): number {
  return clip.timeline_end - clip.timeline_start;
}

/**
 * Rigid group: dest lane is where the anchor lands; others shift by lane index. The group stops
 * where its first clip reaches the show's start, or one of its lanes the first or last lane.
 */
export function computeClipMoves(opts: {
  clips: readonly ClipRow[];
  trackIds: readonly string[];
  movingIds: readonly string[];
  anchorId: string;
  destTrackId: string;
  deltaSec: number;
  clipById?: ReadonlyMap<string, ClipRow>;
}): ClipMoveItem[] {
  const byId = opts.clipById ?? new Map(opts.clips.map((c) => [c.id, c]));
  const anchor = byId.get(opts.anchorId);
  if (!anchor) {
    return [];
  }
  const fromIdx = opts.trackIds.indexOf(anchor.track_id);
  const destIdx = opts.trackIds.indexOf(opts.destTrackId);
  const ids = opts.movingIds.includes(opts.anchorId)
    ? opts.movingIds
    : [opts.anchorId];
  const group = ids.flatMap((id) => byId.get(id) ?? []);
  const lanes = group
    .map((clip) => opts.trackIds.indexOf(clip.track_id))
    .filter((index) => index >= 0);
  const wanted = fromIdx >= 0 && destIdx >= 0 ? destIdx - fromIdx : 0;
  const laneDelta = Math.max(
    -Math.min(...lanes),
    Math.min(opts.trackIds.length - 1 - Math.max(...lanes), wanted),
  );
  const deltaSec = Math.max(
    opts.deltaSec,
    -Math.min(...group.map((clip) => clip.timeline_start)),
  );
  return group.map((clip) => {
    const srcIdx = opts.trackIds.indexOf(clip.track_id);
    const nextIdx = srcIdx < 0 ? Math.max(0, destIdx) : srcIdx + laneDelta;
    return {
      clip_id: clip.id,
      timeline_start: clip.timeline_start + deltaSec,
      track_id: opts.trackIds[nextIdx] ?? clip.track_id,
    };
  });
}

/** Whether the show's start holds a dragged group back from where the pointer has it. */
export function heldAtStart(
  gesture: ClipMoveGesture | null,
  moves: readonly ClipMoveItem[],
  deltaSec: number,
): boolean {
  const from =
    gesture?.clipById?.get(gesture.anchorId) ??
    gesture?.clips.find((clip) => clip.id === gesture.anchorId);
  const to = moves.find((move) => move.clip_id === gesture?.anchorId);
  return (
    from !== undefined &&
    to !== undefined &&
    moves.some((move) => move.timeline_start === 0) &&
    from.timeline_start + deltaSec < to.timeline_start - 1e-6
  );
}

export function snapMoveDeltaSec(opts: {
  anchorStart: number;
  anchorEnd: number;
  deltaSec: number;
  ticks: readonly number[];
  zoomPxPerSec: number;
  playheadSec?: number;
  extraTicks?: readonly number[];
}): number {
  const dur = Math.max(0, opts.anchorEnd - opts.anchorStart);
  const proposedStart = Math.max(0, opts.anchorStart + opts.deltaSec);
  const hasDynamic =
    opts.playheadSec !== undefined || Boolean(opts.extraTicks?.length);
  const snappedStart = hasDynamic
    ? magnetSecWithExtras(
        proposedStart,
        opts.ticks,
        opts.zoomPxPerSec,
        opts.playheadSec,
        opts.extraTicks,
      )
    : magnetSec(proposedStart, opts.ticks, opts.zoomPxPerSec);
  const proposedEnd = proposedStart + dur;
  const snappedEnd = hasDynamic
    ? magnetSecWithExtras(
        proposedEnd,
        opts.ticks,
        opts.zoomPxPerSec,
        opts.playheadSec,
        opts.extraTicks,
      )
    : magnetSec(proposedEnd, opts.ticks, opts.zoomPxPerSec);
  const startPulled = Math.abs(snappedStart - proposedStart) > 1e-12;
  const endPulled = Math.abs(snappedEnd - proposedEnd) > 1e-12;
  if (
    endPulled &&
    (!startPulled ||
      Math.abs(snappedEnd - proposedEnd) <
        Math.abs(snappedStart - proposedStart))
  ) {
    return Math.max(0, snappedEnd - dur) - opts.anchorStart;
  }
  if (startPulled) {
    return snappedStart - opts.anchorStart;
  }
  return proposedStart - opts.anchorStart;
}

export function moveSnapTicks(opts: {
  clips: readonly ClipRow[];
  movingIds: ReadonlySet<string>;
  playheadSec?: number;
  extraTicks?: readonly number[];
}): number[] {
  const ticks = opts.playheadSec !== undefined ? [opts.playheadSec] : [];
  for (const clip of opts.clips) {
    if (opts.movingIds.has(clip.id)) {
      continue;
    }
    ticks.push(clip.timeline_start, clip.timeline_end);
  }
  if (opts.extraTicks) {
    ticks.push(...opts.extraTicks);
  }
  return uniqueTicks(ticks);
}

export function trackIdFromPoint(
  clientX: number,
  clientY: number,
): string | null {
  const el = document.elementFromPoint(clientX, clientY);
  const row = el instanceof Element ? el.closest("[data-track-id]") : null;
  return row?.getAttribute("data-track-id") ?? null;
}

export function waveformTicksToTimeline(
  clip: ClipRow,
  sourceTicks: number[],
): number[] {
  return sourceTicks.map((t) => sourceSecOnClipToTimeline(clip, t));
}

/** A move of less than this (px at the current zoom) is no move… */
export const MOVE_NOOP_PX = 0.5;
/** …nor is one under 0.1 ms, so a snapped move at low zoom still commits. */
export const MOVE_NOOP_MAX_SEC = 1e-4;

export function movesDifferFromClips(
  clips: readonly ClipRow[],
  moves: readonly ClipMoveItem[],
  zoomPxPerSec: number,
): boolean {
  const minSec = Math.min(
    MOVE_NOOP_MAX_SEC,
    MOVE_NOOP_PX / Math.max(zoomPxPerSec, 1e-9),
  );
  const byId = new Map(clips.map((c) => [c.id, c]));
  for (const m of moves) {
    const clip = byId.get(m.clip_id);
    if (!clip) {
      return true;
    }
    if (clip.track_id !== m.track_id) {
      return true;
    }
    if (Math.abs(clip.timeline_start - m.timeline_start) >= minSec) {
      return true;
    }
  }
  return false;
}

export function patchClipsMove<
  T extends {
    clips: { tracks: Record<string, ClipRow[]>; clip_count: number };
    tracks: TrackView[];
    timeline_duration_sec: number;
  },
>(project: T, moves: ClipMoveItem[]): T {
  const byId = new Map(moves.map((m) => [m.clip_id, m]));
  const updated = allClipsFromTracks(project.clips.tracks).map((clip) => {
    const m = byId.get(clip.id);
    if (!m) {
      return clip;
    }
    const dur = clipDurationSec(clip);
    const originId =
      clip.origin_track_id ??
      (m.track_id !== clip.track_id ? clip.track_id : clip.origin_track_id);
    return {
      ...clip,
      track_id: m.track_id,
      timeline_start: m.timeline_start,
      timeline_end: m.timeline_start + dur,
      origin_track_id: originId ?? clip.origin_track_id,
    };
  });
  const tracks: Record<string, ClipRow[]> = {};
  for (const t of project.tracks) {
    tracks[t.id] = [];
  }
  for (const clip of updated) {
    (tracks[clip.track_id] ??= []).push(clip);
  }
  for (const list of Object.values(tracks)) {
    list.sort((a, b) => a.timeline_start - b.timeline_start);
  }
  let duration = 0;
  for (const clip of updated) {
    duration = Math.max(duration, clip.timeline_end);
  }
  return {
    ...project,
    clips: {
      ...project.clips,
      tracks,
      clip_count: updated.length,
    },
    timeline_duration_sec: duration,
  };
}

export type MoveGhost = {
  /** The moved clip on its destination lane; it keeps `origin_track_id`. */
  clip: ClipRow;
  originTrackId: string;
  trackIndex: number;
};

export type LaneMovePreview = {
  previewStartById: Readonly<Record<string, number>>;
  hideIds: ReadonlySet<string>;
  ghosts: readonly MoveGhost[];
};

export const IDLE_LANE_PREVIEW: LaneMovePreview = Object.freeze({
  previewStartById: EMPTY_OBJ,
  hideIds: EMPTY_SET,
  ghosts: EMPTY_ARR,
});

function buildMoveGhost(
  origin: ClipRow,
  placement: ClipMoveItem,
  trackIndex: ReadonlyMap<string, number>,
): MoveGhost {
  const dur = clipDurationSec(origin);
  const originId = originTrackId(origin);
  return {
    clip: {
      ...origin,
      track_id: placement.track_id,
      timeline_start: placement.timeline_start,
      timeline_end: placement.timeline_start + dur,
      origin_track_id: originId,
    },
    originTrackId: originId,
    trackIndex: trackIndex.get(originId) ?? 0,
  };
}

export function laneMovePreviewsByTrack(opts: {
  allClips: readonly ClipRow[];
  tracks: readonly TrackView[];
  placements: readonly ClipMoveItem[] | null;
  clipById?: ReadonlyMap<string, ClipRow>;
  trackIndex?: ReadonlyMap<string, number>;
}): Readonly<Record<string, LaneMovePreview>> {
  if (!opts.placements?.length) {
    return EMPTY_OBJ;
  }
  const clipById =
    opts.clipById ?? new Map(opts.allClips.map((c) => [c.id, c]));
  const trackIndex =
    opts.trackIndex ?? new Map(opts.tracks.map((t, i) => [t.id, i]));
  const mutable: Record<
    string,
    {
      previewStartById: Record<string, number>;
      hideIds: Set<string>;
      ghosts: MoveGhost[];
    }
  > = {};
  const ensure = (trackId: string) =>
    (mutable[trackId] ??= {
      previewStartById: {},
      hideIds: new Set<string>(),
      ghosts: [],
    });
  for (const p of opts.placements) {
    const origin = clipById.get(p.clip_id);
    if (!origin) {
      continue;
    }
    if (origin.track_id === p.track_id) {
      ensure(p.track_id).previewStartById[origin.id] = p.timeline_start;
    } else {
      ensure(origin.track_id).hideIds.add(origin.id);
      ensure(p.track_id).ghosts.push(buildMoveGhost(origin, p, trackIndex));
    }
  }
  return mutable;
}

export function laneMovePreview(opts: {
  trackId: string;
  laneClips?: readonly ClipRow[];
  allClips: readonly ClipRow[];
  tracks: readonly TrackView[];
  placements: readonly ClipMoveItem[] | null;
  clipById?: ReadonlyMap<string, ClipRow>;
  trackIndex?: ReadonlyMap<string, number>;
}): LaneMovePreview {
  if (!opts.placements?.length) {
    // Idle: shared empties, so memoized lanes see equal props.
    return IDLE_LANE_PREVIEW;
  }
  const clipById =
    opts.clipById ?? new Map(opts.allClips.map((c) => [c.id, c]));
  const trackIndex =
    opts.trackIndex ?? new Map(opts.tracks.map((t, i) => [t.id, i]));
  const previewStartById: Record<string, number> = {};
  const hideIds = new Set<string>();
  const ghosts: MoveGhost[] = [];
  let hasStart = false;
  for (const p of opts.placements) {
    const origin = clipById.get(p.clip_id);
    if (!origin) {
      continue;
    }
    if (origin.track_id === opts.trackId && p.track_id !== opts.trackId) {
      hideIds.add(origin.id);
    }
    if (origin.track_id === opts.trackId && p.track_id === opts.trackId) {
      previewStartById[origin.id] = p.timeline_start;
      hasStart = true;
    }
    if (p.track_id === opts.trackId && origin.track_id !== opts.trackId) {
      ghosts.push(buildMoveGhost(origin, p, trackIndex));
    }
  }
  if (!hasStart && hideIds.size === 0 && ghosts.length === 0) {
    return IDLE_LANE_PREVIEW;
  }
  return { previewStartById, hideIds, ghosts };
}

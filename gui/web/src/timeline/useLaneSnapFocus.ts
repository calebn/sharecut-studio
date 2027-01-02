import { useCallback, useLayoutEffect, useMemo, useState } from "react";
import { useDawStore } from "../state/dawStore";
import type { ClipRow } from "../types/project";

export const FOCUS_EPS_SEC = 1e-6;

export interface ClipTimeIndex {
  readonly clips: readonly ClipRow[];
  readonly prefixMaxEnds: Float64Array | null;
}

/** Precompute monotonic prefix max-ends for O(log C) time-point lookup when sorted. */
export function buildClipTimeIndex(clips: readonly ClipRow[]): ClipTimeIndex {
  if (clips.length === 0) {
    return { clips, prefixMaxEnds: new Float64Array(0) };
  }
  const prefixMaxEnds = new Float64Array(clips.length);
  let prevStart = -Infinity;
  let maxEnd = -Infinity;
  for (let i = 0; i < clips.length; i++) {
    const clip = clips[i]!;
    if (clip.timeline_start < prevStart) {
      return { clips, prefixMaxEnds: null };
    }
    prevStart = clip.timeline_start;
    if (clip.timeline_end > maxEnd) {
      maxEnd = clip.timeline_end;
    }
    prefixMaxEnds[i] = maxEnd;
  }
  return { clips, prefixMaxEnds };
}

function encodeClipIds(ids: readonly string[]): string {
  if (ids.length === 0) return "";
  if (ids.length === 1) return ids[0]!;
  return `\0${ids.join("\0")}\0`;
}

/**
 * Encode all clip ids containing `timeSec` (with `FOCUS_EPS_SEC` tolerance).
 * Uses a single clip id string for the common 1-match case to avoid allocations
 * on store selector ticks.
 */
export function findClipIdsAtTime(
  index: ClipTimeIndex,
  timeSec: number,
): string {
  const { clips, prefixMaxEnds } = index;
  const n = clips.length;
  if (n === 0) return "";
  const minEnd = timeSec - FOCUS_EPS_SEC;
  const maxStart = timeSec + FOCUS_EPS_SEC;

  if (prefixMaxEnds == null) {
    const matches: string[] = [];
    for (let i = 0; i < n; i++) {
      const c = clips[i]!;
      if (c.timeline_start <= maxStart && c.timeline_end >= minEnd) {
        matches.push(c.id);
      }
    }
    return encodeClipIds(matches);
  }

  let lo = 0;
  let hi = n;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (clips[mid]!.timeline_start <= maxStart) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }

  let firstMatch: string | null = null;
  let extraMatches: string[] | null = null;
  for (let i = lo - 1; i >= 0; i--) {
    if (prefixMaxEnds[i]! < minEnd) {
      break;
    }
    const c = clips[i]!;
    if (c.timeline_end >= minEnd) {
      if (firstMatch === null) {
        firstMatch = c.id;
      } else {
        if (extraMatches === null) {
          extraMatches = [firstMatch];
        }
        extraMatches.push(c.id);
      }
    }
  }
  if (extraMatches !== null) {
    return `\0${extraMatches.join("\0")}\0`;
  }
  return firstMatch ?? "";
}

/** Combine two encoded clip-id keys produced by `findClipIdsAtTime`. */
export function combineClipKeys(a: string, b: string): string {
  if (a === "") return b;
  if (b === "") return a;
  if (a === b) return a;
  const bodyA = a.charCodeAt(0) === 0 ? a.slice(1, -1) : a;
  const bodyB = b.charCodeAt(0) === 0 ? b.slice(1, -1) : b;
  return `\0${bodyA}\0${bodyB}\0`;
}

/** True when `clipId` is contained in a key encoded by `findClipIdsAtTime` / `combineClipKeys`. */
export function clipKeyMatches(key: string, clipId: string): boolean {
  if (key === "") return false;
  if (key === clipId) return true;
  if (key.charCodeAt(0) !== 0) return false;
  return key.includes(`\0${clipId}\0`);
}

function collectKeyIds(key: string, target: Set<string>): void {
  if (key === "") return;
  if (key.charCodeAt(0) !== 0) {
    target.add(key);
    return;
  }
  for (const part of key.slice(1, -1).split("\0")) {
    if (part) target.add(part);
  }
}

export interface ClipFocusNotifier {
  subscribe: (clipId: string, listener: () => void) => () => void;
  getMask: (clipId: string) => number;
}

interface InternalClipFocusRegistry extends ClipFocusNotifier {
  setIndex: (index: ClipTimeIndex) => void;
  syncFromStore: (s: {
    splitHoverSec: number | null;
    isPlaying: boolean;
    playheadSec: number;
  }) => void;
}

function createClipFocusRegistry(
  initialClips: readonly ClipRow[],
): InternalClipFocusRegistry {
  let index = buildClipTimeIndex(initialClips);
  let splitKey = "";
  let snapKey = "";
  const listeners = new Map<string, Set<() => void>>();

  const compute = (s: {
    splitHoverSec: number | null;
    isPlaying: boolean;
    playheadSec: number;
  }) => {
    const nextSplit =
      s.splitHoverSec == null ? "" : findClipIdsAtTime(index, s.splitHoverSec);
    const playMatch = s.isPlaying
      ? ""
      : findClipIdsAtTime(index, s.playheadSec);
    const nextSnap = combineClipKeys(nextSplit, playMatch);
    return { nextSplit, nextSnap };
  };

  const initial = compute(useDawStore.getState());
  splitKey = initial.nextSplit;
  snapKey = initial.nextSnap;

  const syncFromStore = (s: {
    splitHoverSec: number | null;
    isPlaying: boolean;
    playheadSec: number;
  }) => {
    const { nextSplit, nextSnap } = compute(s);
    if (nextSplit === splitKey && nextSnap === snapKey) {
      return;
    }
    const prevSplit = splitKey;
    const prevSnap = snapKey;
    splitKey = nextSplit;
    snapKey = nextSnap;
    if (listeners.size === 0) {
      return;
    }
    const candidates = new Set<string>();
    collectKeyIds(prevSplit, candidates);
    collectKeyIds(nextSplit, candidates);
    collectKeyIds(prevSnap, candidates);
    collectKeyIds(nextSnap, candidates);
    for (const id of candidates) {
      const fns = listeners.get(id);
      if (!fns) continue;
      const before =
        (clipKeyMatches(prevSplit, id) ? 1 : 0) |
        (clipKeyMatches(prevSnap, id) ? 2 : 0);
      const after =
        (clipKeyMatches(nextSplit, id) ? 1 : 0) |
        (clipKeyMatches(nextSnap, id) ? 2 : 0);
      if (before !== after) {
        for (const fn of fns) fn();
      }
    }
  };

  return {
    subscribe: (clipId, listener) => {
      let set = listeners.get(clipId);
      if (!set) {
        set = new Set();
        listeners.set(clipId, set);
      }
      set.add(listener);
      return () => {
        set.delete(listener);
        if (set.size === 0) listeners.delete(clipId);
      };
    },
    getMask: (clipId) =>
      (clipKeyMatches(splitKey, clipId) ? 1 : 0) |
      (clipKeyMatches(snapKey, clipId) ? 2 : 0),
    setIndex: (nextIndex) => {
      if (nextIndex === index) return;
      index = nextIndex;
      syncFromStore(useDawStore.getState());
    },
    syncFromStore,
  };
}

/**
 * Per-lane O(log C) focus notifier for `splitHoverSec` and paused `playheadSec`.
 * Neither `TrackLane` nor unaffected clips re-render when the cursor or
 * playhead moves; only clip ids whose focus mask changes are notified.
 */
export function useLaneClipFocusNotifier(
  clips: readonly ClipRow[],
): ClipFocusNotifier {
  const index = useMemo(() => buildClipTimeIndex(clips), [clips]);
  const [registry] = useState(() => createClipFocusRegistry(clips));

  useLayoutEffect(() => {
    registry.setIndex(index);
  }, [registry, index]);

  useLayoutEffect(() => {
    let lastSplit = useDawStore.getState().splitHoverSec;
    let lastPlay = useDawStore.getState().playheadSec;
    let lastPlaying = useDawStore.getState().isPlaying;
    return useDawStore.subscribe((s) => {
      if (
        s.splitHoverSec === lastSplit &&
        s.playheadSec === lastPlay &&
        s.isPlaying === lastPlaying
      ) {
        return;
      }
      lastSplit = s.splitHoverSec;
      lastPlay = s.playheadSec;
      lastPlaying = s.isPlaying;
      registry.syncFromStore(s);
    });
  }, [registry]);

  return registry;
}

/**
 * Subscribe once per lane to `splitHoverSec` and paused `playheadSec`, returning
 * encoded clip-id keys so clips do not subscribe individually.
 */
export function useLaneSnapFocus(clips: readonly ClipRow[]): {
  splitClipKey: string;
  snapClipKey: string;
} {
  const index = useMemo(() => buildClipTimeIndex(clips), [clips]);

  const splitClipKey = useDawStore(
    useCallback(
      (s: { splitHoverSec: number | null }) =>
        s.splitHoverSec == null
          ? ""
          : findClipIdsAtTime(index, s.splitHoverSec),
      [index],
    ),
  );

  const snapClipKey = useDawStore(
    useCallback(
      (s: {
        splitHoverSec: number | null;
        isPlaying: boolean;
        playheadSec: number;
      }) => {
        const splitMatch =
          s.splitHoverSec == null
            ? ""
            : findClipIdsAtTime(index, s.splitHoverSec);
        const playMatch = s.isPlaying
          ? ""
          : findClipIdsAtTime(index, s.playheadSec);
        return combineClipKeys(splitMatch, playMatch);
      },
      [index],
    ),
  );

  return { splitClipKey, snapClipKey };
}

import { useCallback, useState, useSyncExternalStore } from "react";
import { useDawStore } from "../state/dawStore";
import { quantizeReviewTimeSec } from "../video/mapReviewShareToPicture";
import { pictureRuns, pictureSec } from "../video/pictureClock";

function noopSubscribe(): () => void {
  return () => undefined;
}

/** The playhead stops this close to the end of the episode, on either side of it. */
const END_SLACK_SEC = 0.1;

/**
 * The last of the ascending `edges` at or before `sec`, or 0 before the first one.
 * At the final edge the stretch before it still counts, so the last picture stays up
 * when playback stops at the end.
 */
function lastEdgeAtOrBefore(edges: readonly number[], sec: number): number {
  const finalEdge = edges.at(-1) ?? 0;
  if (sec >= finalEdge && sec <= finalEdge + END_SLACK_SEC) {
    return edges.at(-2) ?? 0;
  }
  let lo = 0;
  let hi = edges.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if ((edges[mid] ?? 0) <= sec) lo = mid + 1;
    else hi = mid;
  }
  return edges[lo - 1] ?? 0;
}

/**
 * Tracks which stretch of the Review picture is playing without subscribing to
 * raw `playheadSec` ticks in React render state: the value changes only when the
 * picture crosses one of `edges`, or each 10 s when there are none. Attaches zero
 * store listeners when disabled or when an explicit time override is supplied.
 */
export function useQuantizedPlayheadSec(
  enabled: boolean,
  explicitQuantizedSec?: number,
  edges?: readonly number[],
): number | undefined {
  const shouldSubscribe = enabled && explicitQuantizedSec === undefined;

  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      shouldSubscribe ? useDawStore.subscribe(onStoreChange) : noopSubscribe(),
    [shouldSubscribe],
  );

  const getSnapshot = useCallback((): number | undefined => {
    const quantize = (sec: number) =>
      edges?.length
        ? lastEdgeAtOrBefore(edges, sec)
        : quantizeReviewTimeSec(sec);
    if (explicitQuantizedSec !== undefined) {
      return quantize(explicitQuantizedSec);
    }
    if (!enabled) {
      return undefined;
    }
    return quantize(pictureSec());
  }, [edges, enabled, explicitQuantizedSec]);

  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

function underWay(): boolean {
  const transport = useDawStore.getState();
  return pictureRuns(transport) || transport.playheadSec > 0;
}

/**
 * True once *link* has played or its playhead has moved, also after a rewind to 0:00.
 * Renders only when that changes, not on playhead ticks.
 */
export function usePlaybackStarted(enabled: boolean, link: string): boolean {
  const [startedLink, setStartedLink] = useState<string | null>(null);
  const waiting = enabled && startedLink !== link;
  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      waiting ? useDawStore.subscribe(onStoreChange) : noopSubscribe(),
    [waiting],
  );
  const getSnapshot = useCallback(() => waiting && underWay(), [waiting]);
  const now = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  if (now) setStartedLink(link);
  return now || (enabled && startedLink === link);
}

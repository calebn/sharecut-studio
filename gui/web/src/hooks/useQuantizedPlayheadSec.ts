import { useCallback, useSyncExternalStore } from "react";
import { useDawStore } from "../state/dawStore";
import { quantizeReviewTimeSec } from "../video/mapReviewShareToPicture";

function noopSubscribe(): () => void {
  return () => undefined;
}

/**
 * Tracks the quantized 10 s playback bucket for Review-with-Picture without
 * subscribing to raw `playheadSec` ticks in React render state. Attaches zero
 * store listeners when disabled or when an explicit time override is supplied.
 */
export function useQuantizedPlayheadSec(
  enabled: boolean,
  explicitQuantizedSec?: number,
): number | undefined {
  const shouldSubscribe = enabled && explicitQuantizedSec === undefined;

  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      shouldSubscribe ? useDawStore.subscribe(onStoreChange) : noopSubscribe(),
    [shouldSubscribe],
  );

  const getSnapshot = useCallback((): number | undefined => {
    if (explicitQuantizedSec !== undefined) {
      return quantizeReviewTimeSec(explicitQuantizedSec);
    }
    if (!enabled) {
      return undefined;
    }
    return quantizeReviewTimeSec(useDawStore.getState().playheadSec);
  }, [enabled, explicitQuantizedSec]);

  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

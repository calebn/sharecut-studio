import { useEffect, useLayoutEffect, useRef } from "react";
import { useSnapTicks } from "../hooks/useSnapTicks";
import { useDawStore } from "../state/dawStore";
import { useCoachTipDismiss } from "../system/useCoachTip";
import type { ClipRow } from "../types/project";
import { releaseCoachTip } from "../utils/coachTip";
import type { RippleTrim } from "../utils/ripplePreview";
import { useHoldTimelineMetrics } from "./timelineMetrics";

export function ClipSnapTickBridge({
  clip,
  trackId,
  sourceStart,
  sourceEnd,
  trimFocusSourceSec,
  enabled,
  onTicks,
}: {
  clip: ClipRow;
  trackId: string;
  sourceStart: number;
  sourceEnd: number;
  trimFocusSourceSec: number | null;
  enabled: boolean;
  onTicks: (ticks: number[]) => void;
}) {
  const ticks = useSnapTicks({
    clip,
    trackId,
    sourceStart,
    sourceEnd,
    trimFocusSourceSec,
    enabled,
  });
  useLayoutEffect(() => {
    onTicks(ticks);
  }, [ticks, onTicks]);
  return null;
}

export function ClipTrimCoachBridge({ owner }: { owner: symbol }) {
  useCoachTipDismiss("trim", owner, true);
  useEffect(() => () => releaseCoachTip(owner), [owner]);
  return null;
}

/** Mounted only while a clip's trim, fade, or roll gesture is active. */
export function ClipActiveEdgeEffects({
  holdingMetrics,
  ripple,
  trimCommitting,
}: {
  holdingMetrics: boolean;
  ripple: RippleTrim | null;
  trimCommitting: boolean;
}) {
  useHoldTimelineMetrics(holdingMetrics);
  const publishedRipple = useRef(false);
  const wasCommittingRef = useRef(false);
  useLayoutEffect(() => {
    if (trimCommitting) wasCommittingRef.current = true;
  }, [trimCommitting]);
  useLayoutEffect(() => {
    const store = useDawStore.getState();
    if (ripple) {
      if (!publishedRipple.current) {
        wasCommittingRef.current = trimCommitting;
      }
      publishedRipple.current = true;
      store.setRippleTrim(ripple);
    } else if (publishedRipple.current) {
      publishedRipple.current = false;
      const settle = wasCommittingRef.current;
      wasCommittingRef.current = false;
      store.setRippleTrim(null, settle);
    }
  }, [ripple, trimCommitting]);
  useLayoutEffect(
    () => () => {
      if (publishedRipple.current) {
        useDawStore.getState().setRippleTrim(null, wasCommittingRef.current);
      }
    },
    [],
  );
  return null;
}

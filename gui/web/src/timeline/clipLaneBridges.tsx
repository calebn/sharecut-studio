import { useEffect, useLayoutEffect } from "react";
import { useSnapTicks } from "../hooks/useSnapTicks";
import { useCoachTipDismiss } from "../system/useCoachTip";
import type { ClipRow } from "../types/project";
import { releaseCoachTip } from "../utils/coachTip";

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

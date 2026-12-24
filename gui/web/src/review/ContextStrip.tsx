import { useMemo } from "react";
import { useSeekFraction } from "../stage/frame/useSeekFraction";
import { useDawStore } from "../state/dawStore";
import { OverviewStrip, type OverviewTick } from "../system/OverviewStrip";
import type { ReviewItem } from "./reviewQueueModel";

/** 32 px Overview strip above the Player. */
export function ContextStrip({
  items,
  duration,
  selectedId,
  peaks,
}: {
  items: readonly ReviewItem[];
  /** Episode length in seconds. */
  duration: number;
  selectedId: string | null;
  peaks?: readonly number[];
}) {
  const playheadSec = useDawStore((s) => s.playheadSec);
  const { onSeek, onScrub } = useSeekFraction(duration);
  const ticks = useMemo<OverviewTick[]>(
    () =>
      items
        .filter((item) => item.result === undefined && Number.isFinite(item.at))
        .map((item) => ({
          at: duration > 0 ? item.at / duration : 0,
          kind: item.kind === "comment" ? "comment" : "suggestion",
          current: item.id === selectedId,
        })),
    [items, duration, selectedId],
  );
  return (
    <OverviewStrip
      height={32}
      label="Episode overview, queue markers"
      peaks={peaks}
      ticks={ticks}
      playhead={duration > 0 ? playheadSec / duration : 0}
      duration={duration}
      onSeek={onSeek}
      onScrub={onScrub}
    />
  );
}

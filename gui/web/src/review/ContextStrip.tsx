import { memo, useMemo } from "react";
import { useSeekFraction } from "../stage/frame/useSeekFraction";
import { useDawStore } from "../state/dawStore";
import { OverviewStrip, type OverviewTick } from "../system/OverviewStrip";
import type { ReviewItem } from "./reviewQueueModel";

const ContextStripPlayhead = memo(function ContextStripPlayhead({
  duration,
  peaks,
  ticks,
  onSeek,
  onScrub,
}: {
  duration: number;
  peaks?: readonly number[];
  ticks: readonly OverviewTick[];
  onSeek: (fraction: number) => void;
  onScrub: (phase: "start" | "cancel") => void;
}) {
  const playheadSec = useDawStore((s) => s.playheadSec);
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
});

/** 32 px Overview strip above the Player. */
export const ContextStrip = memo(function ContextStrip({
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
    <ContextStripPlayhead
      duration={duration}
      peaks={peaks}
      ticks={ticks}
      onSeek={onSeek}
      onScrub={onScrub}
    />
  );
});

import { memo, useMemo } from "react";
import type { AppliedEditRecord, ClipRow } from "../types/project";
import { isRestorableMuteRecord } from "../utils/appliedRecords";
import { appliedKind, markerVariant } from "../utils/editMarkerRegistry";
import { appliedEditTicks, visibleAppliedTicks } from "./appliedEditTicks";
import type { LaneViewportWindow } from "./useLaneViewportWindow";

interface AppliedEditOverlayProps {
  records: readonly AppliedEditRecord[];
  clips: readonly ClipRow[];
  trackId: string;
  zoomPxPerSec: number;
  viewWindow?: LaneViewportWindow | null;
}

const nonRestorableCache = new WeakMap<
  readonly AppliedEditRecord[],
  readonly AppliedEditRecord[]
>();

function nonRestorableRecordsOf(
  records: readonly AppliedEditRecord[],
): readonly AppliedEditRecord[] {
  const cached = nonRestorableCache.get(records);
  if (cached) return cached;
  let filtered: AppliedEditRecord[] | null = null;
  for (let i = 0; i < records.length; i += 1) {
    const rec = records[i]!;
    if (isRestorableMuteRecord(rec)) {
      if (filtered === null) filtered = records.slice(0, i);
    } else if (filtered !== null) {
      filtered.push(rec);
    }
  }
  const result = filtered ?? records;
  nonRestorableCache.set(records, result);
  return result;
}

/**
 * Visual markers for applied mutes and edges, projected through the lane's current clips
 * (#527) so later ripples move them to the post-edit join instead of the stale
 * pre-edit range. A record that no longer maps to a clip has no marker. Cut seams are
 * Seam diamonds (SeamLayer), not ticks. Dense cut stacks cannot meet WCAG 2.5.8 as
 * individual 24px buttons, so ticks are non-interactive, carry no hover title and sit
 * in an `aria-hidden`, `pointer-events: none` layer; the tests pin this and include an
 * axe check.
 */
export const AppliedEditOverlay = memo(function AppliedEditOverlay({
  records,
  clips,
  trackId,
  zoomPxPerSec,
  viewWindow = null,
}: AppliedEditOverlayProps) {
  // `appliedEditTicks` still filters by `trackId` on purpose, though
  // TimelineView passes this lane its own slice (see PendingEditOverlay).
  // Individually restorable automatic mutes are rendered interactively by `AppliedMuteLayer`.
  const { ticks, secs, sorted } = useMemo(() => {
    const out = appliedEditTicks(
      nonRestorableRecordsOf(records),
      trackId,
      clips,
    );
    let allFinite = true;
    for (let i = 0; i < out.length; i += 1) {
      if (!Number.isFinite(out[i]!.sec)) {
        allFinite = false;
        break;
      }
    }
    if (allFinite) {
      out.sort((a, b) => a.sec - b.sec);
    }
    return {
      ticks: out,
      secs: allFinite ? out.map((t) => t.sec) : [],
      sorted: allFinite,
    };
  }, [records, trackId, clips]);
  const visibleTicks = useMemo(
    () =>
      sorted
        ? visibleAppliedTicks(ticks, secs, zoomPxPerSec, viewWindow)
        : !viewWindow || zoomPxPerSec <= 0
          ? ticks
          : ticks.filter((tick) => {
              const xPx = tick.sec * zoomPxPerSec;
              return xPx >= viewWindow.leftPx && xPx <= viewWindow.rightPx;
            }),
    [ticks, secs, sorted, viewWindow, zoomPxPerSec],
  );

  if (visibleTicks.length === 0) {
    return null;
  }

  return (
    <div className="applied-edit-layer" aria-hidden="true">
      {visibleTicks.map((t) => (
        <div
          key={t.key}
          className={`applied-tick applied-tick--${markerVariant(appliedKind(t))}`}
          style={{ left: t.sec * zoomPxPerSec }}
        />
      ))}
    </div>
  );
});

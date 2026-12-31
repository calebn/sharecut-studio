import { memo, useMemo } from "react";
import { runPointerCommand } from "../commands/pointer";
import {
  type AppliedMuteTarget,
  appliedMuteLabel,
  appliedMutesOnTrack,
} from "../edit/appliedMute";
import { SPACE_PLAYS } from "../keymap/typing";
import { SystemIcon } from "../system/SystemIcon";
import type { AppliedEditRecord, ClipRow } from "../types/project";
import { tip } from "../ui/tip";
import { appliedEditTitle } from "../utils/appliedRecords";
import { hitTargetProps } from "./hitTargets";
import { windowedIntervals } from "./intervalWindow";
import type { LaneViewportWindow } from "./useLaneViewportWindow";
import "./AppliedMuteLayer.css";

const muteStartOf = (mute: AppliedMuteTarget): number => mute.timelineStart;
const muteEndOf = (mute: AppliedMuteTarget): number => mute.timelineEnd;

interface AppliedMuteLayerProps {
  records: readonly AppliedEditRecord[];
  clips: readonly ClipRow[];
  trackId: string;
  zoomPxPerSec: number;
  selectedId: string | null;
  onSelect: (recordId: string) => void;
  viewWindow?: LaneViewportWindow | null;
}

/**
 * Interactive targets for individually restorable automatic mutes on one
 * lane, projected onto current clips so later ripples keep each target at its
 * post-edit timeline span. Distinct from cut/split `Seam` diamonds.
 */
export const AppliedMuteLayer = memo(function AppliedMuteLayer({
  records,
  clips,
  trackId,
  zoomPxPerSec,
  selectedId,
  onSelect,
  viewWindow = null,
}: AppliedMuteLayerProps) {
  const mutes = useMemo(
    () => appliedMutesOnTrack(records, trackId, clips),
    [records, trackId, clips],
  );
  const muteIndexById = useMemo(
    () => new Map(mutes.map((mute, idx) => [mute.record.id, idx])),
    [mutes],
  );
  const visibleMutes = useMemo(() => {
    if (!viewWindow || zoomPxPerSec <= 0) {
      return mutes;
    }
    const { leftPx, rightPx } = viewWindow;
    const retainedIndex =
      selectedId != null ? (muteIndexById.get(selectedId) ?? -1) : -1;
    return windowedIntervals(
      mutes,
      muteStartOf,
      muteEndOf,
      leftPx / zoomPxPerSec,
      rightPx / zoomPxPerSec,
      (mute) =>
        mute.timelineEnd * zoomPxPerSec >= leftPx &&
        mute.timelineStart * zoomPxPerSec <= rightPx,
      retainedIndex,
    );
  }, [mutes, muteIndexById, viewWindow, zoomPxPerSec, selectedId]);

  if (visibleMutes.length === 0) {
    return null;
  }

  return (
    <>
      <div className="applied-mute-layer" aria-hidden="true">
        {visibleMutes.map((mute) => {
          const leftPx = mute.timelineStart * zoomPxPerSec;
          const widthPx = Math.max(
            2,
            (mute.timelineEnd - mute.timelineStart) * zoomPxPerSec,
          );
          return (
            <div
              key={mute.record.id}
              className="applied-mute-band"
              data-selected={mute.record.id === selectedId ? "true" : undefined}
              style={{ left: leftPx, width: widthPx }}
            />
          );
        })}
      </div>
      {visibleMutes.map((mute) => {
        const selected = mute.record.id === selectedId;
        const label = appliedMuteLabel(mute);
        const centerPx =
          ((mute.timelineStart + mute.timelineEnd) / 2) * zoomPxPerSec;
        return (
          <span
            key={mute.record.id}
            className="applied-mute-mark"
            data-applied-mute-id={mute.record.id}
            style={{ left: centerPx }}
          >
            <button
              type="button"
              className="applied-mute-hit"
              {...SPACE_PLAYS}
              aria-label={label}
              aria-pressed={selected}
              {...hitTargetProps(
                "applied-mute",
                mute.record.id,
                mute.timelineStart,
                {
                  selected,
                  detail: appliedEditTitle(mute.record),
                },
              )}
              onClick={(event) => {
                event.stopPropagation();
                onSelect(mute.record.id);
              }}
              onDoubleClick={(event) => {
                event.stopPropagation();
                onSelect(mute.record.id);
                runPointerCommand("edit.inspect", { open: true });
              }}
              {...tip(label)}
            >
              <span className="applied-mute-pill" aria-hidden="true">
                <SystemIcon name="volume-x" size={12} />
              </span>
            </button>
          </span>
        );
      })}
    </>
  );
});

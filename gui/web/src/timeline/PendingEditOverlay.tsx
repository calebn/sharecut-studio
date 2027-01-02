import { memo } from "react";
import { canSuggestStructural } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { pickDaw, useDaw } from "../state/useDaw";
import { EMPTY_OBJ } from "../utils/empty";
import {
  PendingEditOverlayView,
  type PendingEditOverlayViewProps,
} from "./PendingEditOverlayView";
import {
  commitPendingSpan,
  type PendingLaneEnv,
  usePendingLaneEnv,
} from "./pendingLaneEnv";

type PendingEditOverlayProps = Omit<
  PendingEditOverlayViewProps,
  "clipsByTrack" | "projectPath" | "canAdjust" | "onCommitSpan" | "env"
>;

function sameHitArea(
  a: PendingEditOverlayProps["hitArea"],
  b: PendingEditOverlayProps["hitArea"],
): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return Object.is(a.leftPx, b.leftPx) && Object.is(a.rightPx, b.rightPx);
}

function arePendingOverlayPropsEqual(
  prev: PendingEditOverlayProps,
  next: PendingEditOverlayProps,
): boolean {
  return (
    prev.edits === next.edits &&
    prev.trackId === next.trackId &&
    prev.zoomPxPerSec === next.zoomPxPerSec &&
    prev.selectedId === next.selectedId &&
    prev.selected === next.selected &&
    prev.timelineWidthPx === next.timelineWidthPx &&
    prev.tabStop === next.tabStop &&
    prev.onlySpan === next.onlySpan &&
    prev.hitAreas === next.hitAreas &&
    prev.onSelect === next.onSelect &&
    sameHitArea(prev.hitArea, next.hitArea)
  );
}

function PendingEditOverlayFromEnv({
  props,
  env,
}: {
  props: PendingEditOverlayProps;
  env: PendingLaneEnv;
}) {
  return (
    <PendingEditOverlayView
      {...props}
      env={env}
      projectPath={env.projectPath}
      clipsByTrack={env.clipsByTrack}
      canAdjust={env.canAdjust}
      onCommitSpan={env.onCommitSpan}
    />
  );
}

function PendingEditOverlayStore(props: PendingEditOverlayProps) {
  const { projectPath, guestMode, shareCapabilities, frozenReview } = useDaw(
    pickDaw("projectPath", "guestMode", "shareCapabilities", "frozenReview"),
  );
  const clipsByTrack = useDawStore(
    (state) => state.project?.clips.tracks ?? EMPTY_OBJ,
  );
  const canAdjust =
    !frozenReview &&
    canSuggestStructural(projectPath, guestMode, shareCapabilities);
  return (
    <PendingEditOverlayView
      {...props}
      projectPath={projectPath}
      clipsByTrack={clipsByTrack}
      canAdjust={canAdjust}
      onCommitSpan={commitPendingSpan}
    />
  );
}

export const PendingEditOverlay = memo(function PendingEditOverlay(
  props: PendingEditOverlayProps,
) {
  const env = usePendingLaneEnv();
  if (env) {
    return <PendingEditOverlayFromEnv props={props} env={env} />;
  }
  return <PendingEditOverlayStore {...props} />;
}, arePendingOverlayPropsEqual);

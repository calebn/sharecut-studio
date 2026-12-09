import { useCallback, useMemo, useState } from "react";
import type { ClipRow, PendingEditView, TrackView } from "../types/project";
import { activeLaneFor } from "./timelineFocusOrder";

type FocusedLane = { laneId: string; selectionKey: string };

export function useActiveLane(
  tracks: readonly TrackView[] | undefined,
  clipsByTrack: Readonly<Record<string, readonly ClipRow[]>> | undefined,
  pendingByTrack: Readonly<Record<string, readonly PendingEditView[]>>,
  selectedTrackIds: readonly string[],
): { activeLaneId: string | null; onLaneFocus: (laneId: string) => void } {
  const laneIds = useMemo(() => tracks?.map((t) => t.id) ?? [], [tracks]);
  const hasItems = (laneId: string) =>
    (clipsByTrack?.[laneId]?.length ?? 0) > 0 ||
    (pendingByTrack[laneId] ?? []).some(
      (edit) => edit.mappable && edit.timeline_spans.length > 0,
    );
  const selectionKey = selectedTrackIds.join("\n");
  const [focused, setFocused] = useState<FocusedLane | null>(null);
  const activeLaneId =
    focused?.selectionKey === selectionKey &&
    laneIds.includes(focused.laneId) &&
    hasItems(focused.laneId)
      ? focused.laneId
      : activeLaneFor(laneIds, selectedTrackIds, hasItems);
  const onLaneFocus = useCallback(
    (laneId: string) =>
      setFocused((held) =>
        held?.laneId === laneId && held.selectionKey === selectionKey
          ? held
          : { laneId, selectionKey },
      ),
    [selectionKey],
  );
  return { activeLaneId, onLaneFocus };
}

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  insertSegment,
  previewSegmentInsert,
  type SegmentInsertRequest,
} from "../../api";
import { selectionAnchor } from "../../commands/timelineReveal";
import { timelineEndSec } from "../../edit/pickupTarget";
import {
  segmentInsertAbandonedMessage,
  segmentInsertedAbandonedMessage,
  segmentInsertedMessage,
  segmentInsertMessage,
  segmentInsertQueuedAbandonedMessage,
  segmentInsertQueuedMessage,
} from "../../edit/segmentInsertMessages";
import { useViewportClass } from "../../hooks/useViewportClass";
import { useSegmentLibrary } from "../../segments/useSegmentLibrary";
import { InsertSegmentCard } from "../../stages/edit/InsertSegmentCard";
import { useDawStore } from "../../state/dawStore";
import { SEGMENT_TIMELINE_CHANGED_CODE } from "../../utils/apiError";

const anchorElementOf = () =>
  selectionAnchor.get() ??
  document.querySelector<HTMLElement>(".playhead, .timeline-area");

function OpenInsertSegmentHost() {
  const setOpen = useDawStore((s) => s.setInsertSegmentOpen);
  const phone = useViewportClass() === "phone";
  const library = useSegmentLibrary();
  const [held] = useState(() => {
    const s = useDawStore.getState();
    const episodeTitle = s.project?.meta.name.trim() || null;
    return {
      projectPath: s.projectPath,
      episodeTitle,
      playheadSec: s.playheadSec,
      timelineEnd: s.project ? timelineEndSec(s.project) : 0,
    };
  });
  const anchorElement = useMemo(() => anchorElementOf(), []);
  const anchorRef = useMemo(
    () => ({ current: anchorElement }),
    [anchorElement],
  );

  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const { projectPath, episodeTitle } = held;
  const currentPath = useDawStore((s) => s.projectPath);
  useEffect(() => {
    if (currentPath !== projectPath) setOpen(false);
  }, [currentPath, projectPath, setOpen]);
  const loadPreview = useCallback(
    (request: SegmentInsertRequest, signal: AbortSignal) =>
      previewSegmentInsert(projectPath, request, signal),
    [projectPath],
  );
  const onInsert = async ({
    name,
    request,
    commandId,
  }: {
    name: string;
    request: SegmentInsertRequest;
    commandId: string;
  }) => {
    const { announceStatus } = useDawStore.getState();
    const leftEpisode = () =>
      useDawStore.getState().projectPath !== projectPath;
    const cardStillOpen = () => mounted.current && !leftEpisode();
    let outcome: Awaited<ReturnType<typeof insertSegment>>;
    try {
      outcome = await insertSegment(projectPath, request, {
        command_id: commandId,
        refusalInline: SEGMENT_TIMELINE_CHANGED_CODE,
      });
    } catch (error) {
      if (leftEpisode()) {
        announceStatus(
          segmentInsertAbandonedMessage(name, error, episodeTitle),
          { tone: "error" },
        );
        return;
      }
      if (!cardStillOpen()) {
        announceStatus(segmentInsertMessage(error), { tone: "error" });
        return;
      }
      throw error;
    }
    if (outcome.queued) {
      announceStatus(
        leftEpisode()
          ? segmentInsertQueuedAbandonedMessage(name, episodeTitle)
          : segmentInsertQueuedMessage(name),
      );
      return;
    }
    if (leftEpisode()) {
      announceStatus(segmentInsertedAbandonedMessage(name, episodeTitle));
      return;
    }
    announceStatus(
      segmentInsertedMessage(name, outcome.applied),
      outcome.historyHead ? { undo: outcome.historyHead } : undefined,
    );
  };
  const common = {
    rows: library.rows,
    loadError: library.error,
    onRetryLoad: library.reload,
    playheadSec: held.playheadSec,
    timelineEnd: held.timelineEnd,
    loadPreview,
    onInsert,
    onClose: () => {
      if (mounted.current) setOpen(false);
    },
  };
  return phone || !anchorElement ? (
    <InsertSegmentCard {...common} form="bottom" open />
  ) : (
    <InsertSegmentCard {...common} anchorRef={anchorRef} />
  );
}

export function InsertSegmentHost() {
  const open = useDawStore((s) => s.chrome.insertSegmentOpen);
  return open ? <OpenInsertSegmentHost /> : null;
}

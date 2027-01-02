import { createContext, useContext, useId, useMemo } from "react";
import { pendingEditBaseline, updatePendingEdit } from "../api";
import { canRetimePendingEdit, canSuggestStructural } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { pickDaw, useDaw } from "../state/useDaw";
import type { PointerKind } from "../types/pointerKind";
import type { ClipRow, PendingEditView, Selection } from "../types/project";
import { isPendingProposalOp } from "../utils/edits";
import { EMPTY_OBJ, EMPTY_SET } from "../utils/empty";
import {
  drawnLaneEntries,
  laneEntries,
  type PendingLaneEntry,
  pendingLaneEntries,
} from "./laneEntries";
import { lodPendingPlan } from "./lodLaneItems";
import { lanePendingHitAreas } from "./pendingHitAreas";
import { pendingHitMinPx, rootRem } from "./pendingOverlayViewport";
import {
  useLaneViewportWindow,
  VIRTUALIZE_MIN_CLIPS,
} from "./useLaneViewportWindow";

export type PendingLaneCommitSpan = (
  projectPath: string,
  projectEpoch: number,
  editId: string,
  expectedSourceStart: number,
  expectedSourceEnd: number,
  sourceStart: number,
  sourceEnd: number,
) => Promise<void> | void;

export interface PendingLaneEnv {
  readonly projectPath: string;
  readonly projectEpoch: number;
  readonly shareCapabilities: string[] | null;
  readonly shareAuthor: string | null;
  readonly frozenReview: boolean;
  readonly canAdjust: boolean;
  readonly pointerKind: PointerKind;
  readonly clipsByTrack: Record<string, ClipRow[]>;
  readonly onCommitSpan: PendingLaneCommitSpan;
  readonly edgeHintId: string;
  readonly rootRemPx: number;
}

export async function commitPendingSpan(
  capturedPath: string,
  capturedEpoch: number,
  editId: string,
  expectedSourceStart: number,
  expectedSourceEnd: number,
  sourceStart: number,
  sourceEnd: number,
): Promise<void> {
  const state = useDawStore.getState();
  const current = state.project?.pending_edits.find(
    (edit) => edit.id === editId,
  );
  if (
    state.projectPath !== capturedPath ||
    state.projectEpoch !== capturedEpoch ||
    !current ||
    !canRetimePendingEdit(
      state.projectPath,
      state.shareCapabilities,
      state.shareAuthor,
      current.author,
      state.frozenReview,
    ) ||
    current.exact_range ||
    current.timebase === "timeline" ||
    isPendingProposalOp(current.type) ||
    current.source_start !== expectedSourceStart ||
    current.source_end !== expectedSourceEnd
  ) {
    return;
  }
  await updatePendingEdit(
    capturedPath,
    editId,
    sourceStart,
    sourceEnd,
    false,
    undefined,
    pendingEditBaseline(current),
    // A refused drag says so on the status line and snaps back; a Needs attention row would replace that sentence.
    { refusalInline: true },
  );
}

const PendingLaneEnvContext = createContext<PendingLaneEnv | null>(null);

export const PendingLaneEnvProvider = PendingLaneEnvContext.Provider;

export function usePendingLaneEnv(): PendingLaneEnv | null {
  return useContext(PendingLaneEnvContext);
}

function useWindowedTrackPending(opts: {
  trackId: string;
  clips: readonly ClipRow[];
  clipIndices: readonly number[];
  pendingEdits: readonly PendingEditView[];
  selection: Selection;
  retimingEditId: string | null;
  pointerKind: PointerKind;
  zoomPxPerSec: number;
  width: number;
  focusedId: string | null;
}) {
  const {
    trackId,
    clips,
    clipIndices,
    pendingEdits,
    selection,
    retimingEditId,
    pointerKind,
    zoomPxPerSec,
    width,
    focusedId,
  } = opts;
  const pendingEntries = useMemo(
    () => pendingLaneEntries(pendingEdits, trackId),
    [pendingEdits, trackId],
  );
  const allEntries = useMemo(
    () => laneEntries(clips, clipIndices, pendingEntries),
    [clips, clipIndices, pendingEntries],
  );
  const pendingWindow = useLaneViewportWindow(
    pendingEntries.length > VIRTUALIZE_MIN_CLIPS,
    width,
  );
  const selectedEditId = selection?.kind === "pending" ? selection.id : null;
  const retainEditIds = useMemo<ReadonlySet<string>>(() => {
    if (selectedEditId === null && retimingEditId === null) return EMPTY_SET;
    const ids = new Set<string>();
    if (selectedEditId !== null) ids.add(selectedEditId);
    if (retimingEditId !== null) ids.add(retimingEditId);
    return ids;
  }, [selectedEditId, retimingEditId]);
  const drawnEntries = useMemo(
    () =>
      drawnLaneEntries({
        entries: allEntries,
        zoomPxPerSec,
        window: pendingWindow,
        retainEditIds,
        focusedId,
      }),
    [allEntries, zoomPxPerSec, pendingWindow, retainEditIds, focusedId],
  );
  const lodPending = useMemo(
    () =>
      lodPendingPlan({
        entries: drawnEntries,
        zoomPxPerSec,
        retainEditIds,
        focusedId,
      }),
    [drawnEntries, zoomPxPerSec, retainEditIds, focusedId],
  );
  const entries = lodPending.entries;
  const interactivePendingEntries = useMemo(
    () =>
      entries.filter(
        (entry): entry is PendingLaneEntry => entry.kind === "pending",
      ),
    [entries],
  );
  const hitMinPx = pendingHitMinPx(pointerKind === "coarse");
  const pendingHitAreas = useMemo(
    () =>
      lanePendingHitAreas(
        interactivePendingEntries,
        zoomPxPerSec,
        hitMinPx,
        width,
      ),
    [interactivePendingEntries, zoomPxPerSec, hitMinPx, width],
  );
  return {
    entries,
    coalescedPendingRuns: lodPending.coalescedRuns,
    pendingHitAreas,
    selectedEditId,
  };
}

/**
 * Subscribe once per lane and plan windowed + coalesced LOD pending overlays
 * with identity-stable `PendingHitArea` entries so unchanged overlays hit `memo`.
 */
export function useTrackPendingLayout(opts: {
  projectPath: string;
  trackId: string;
  clips: readonly ClipRow[];
  clipIndices: readonly number[];
  pendingEdits: readonly PendingEditView[];
  selection: Selection;
  zoomPxPerSec: number;
  width: number;
  focusedId: string | null;
}) {
  const {
    projectPath,
    trackId,
    clips,
    clipIndices,
    pendingEdits,
    selection,
    zoomPxPerSec,
    width,
    focusedId,
  } = opts;
  const {
    projectEpoch,
    guestMode,
    shareCapabilities,
    shareAuthor,
    frozenReview,
  } = useDaw(
    pickDaw(
      "projectEpoch",
      "guestMode",
      "shareCapabilities",
      "shareAuthor",
      "frozenReview",
    ),
  );
  const clipsByTrack = useDawStore(
    (state) => state.project?.clips.tracks ?? EMPTY_OBJ,
  );
  const pointerKind = useDawStore((state) => state.pointerKind);
  const retimingEditId = useDawStore((s) => s.pendingRetimeInFlight);
  const canAdjust =
    !frozenReview &&
    canSuggestStructural(projectPath, guestMode, shareCapabilities);
  const edgeHintId = useId();
  const rootRemPx = rootRem();
  const pendingEnv = useMemo<PendingLaneEnv>(
    () => ({
      projectPath,
      projectEpoch,
      shareCapabilities,
      shareAuthor,
      frozenReview,
      canAdjust,
      pointerKind,
      clipsByTrack,
      onCommitSpan: commitPendingSpan,
      edgeHintId,
      rootRemPx,
    }),
    [
      projectPath,
      projectEpoch,
      shareCapabilities,
      shareAuthor,
      frozenReview,
      canAdjust,
      pointerKind,
      clipsByTrack,
      edgeHintId,
      rootRemPx,
    ],
  );
  const layout = useWindowedTrackPending({
    trackId,
    clips,
    clipIndices,
    pendingEdits,
    selection,
    retimingEditId,
    pointerKind,
    zoomPxPerSec,
    width,
    focusedId,
  });
  return { pendingEnv, ...layout };
}

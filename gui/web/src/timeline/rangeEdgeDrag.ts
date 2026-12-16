import { useCallback, useRef } from "react";
import {
  clampSpan,
  makeRangeTarget,
  resolveSelectionRange,
} from "../edit/rangeSelection";
import { useDawStore } from "../state/dawStore";
import { isRangeSelection } from "../state/selection";
import type { RangeDraft } from "../state/types";
import { RULER_MIN_SELECTION, type RulerEdge } from "../system/Ruler";
import { round3 } from "../system/rulerMath";
import type { ProjectView, Selection } from "../types/project";
import { captureTimelineSelectionRestore } from "./captureTimelineSelectionRestore";
import { chosenScope } from "./rangeFieldPlan";

/**
 * The one span the ruler band and the lane tabs draw handles for: a
 * single-interval range, a transcript range that resolves to one, or an armed
 * Select range draft. Null when there is none (or more than one interval).
 */
export function resolveRulerRange(
  project: ProjectView | null,
  selection: Selection,
  rangeArmed: boolean,
  rangeDraft: RangeDraft | null,
  sessionSec: number,
): { start: number; end: number; trackIds: readonly string[] } | null {
  if (!project) return null;
  if (selection?.kind === "range") {
    const intervals = selection.target.intervals;
    if (intervals.length !== 1) return null;
    const iv = intervals[0]!;
    return {
      start: iv.start,
      end: iv.end,
      trackIds: chosenScope(project, selection.target.track_ids),
    };
  }
  if (selection?.kind === "transcriptRange") {
    const res = resolveSelectionRange(project, selection);
    if (res.targets.length !== 1) return null;
    const target = res.targets[0]!;
    if (target.intervals.length !== 1) return null;
    const iv = target.intervals[0]!;
    return {
      start: iv.start,
      end: iv.end,
      trackIds: chosenScope(project, target.track_ids),
    };
  }
  if (rangeArmed && rangeDraft != null && !isRangeSelection(selection)) {
    const span = clampSpan(rangeDraft, sessionSec);
    if (!span) return null;
    return {
      start: span.start,
      end: span.end,
      trackIds: chosenScope(project, rangeDraft.trackIds),
    };
  }
  return null;
}

type DragSnapshot = {
  restoreSelection: ReturnType<typeof captureTimelineSelectionRestore>;
  rangeArmed: boolean;
  rangeDraft: RangeDraft | null;
  epoch: number;
  painted: Selection;
  moved: boolean;
  start: number;
  end: number;
  trackIds: readonly string[];
};

/**
 * Dragging one edge of the selected range, shared by the ruler band's handles
 * and the lane tabs: each move paints the range (one interval, its scope kept);
 * a drag that ends uncommitted (Escape, a lost capture) puts the selection, and
 * an armed Select range, back as they were. A new project or another selection
 * mid-drag ends it.
 */
export function useRangeEdgeDrag(sessionSec: number) {
  const snapshot = useRef<DragSnapshot | null>(null);
  const apply = useCallback(
    (nextStart: number, nextEnd: number, trackIds: readonly string[]) => {
      const liveProject = useDawStore.getState().project;
      if (!liveProject || trackIds.length === 0) return false;
      const s = round3(nextStart);
      const e = round3(nextEnd);
      if (e - s < RULER_MIN_SELECTION) return false;
      const target = makeRangeTarget(
        liveProject,
        [{ start: s, end: e }],
        trackIds,
      );
      if (!target) return false;
      useDawStore
        .getState()
        .setSelection({ kind: "range", target }, { shownOn: ["timeline"] });
      return true;
    },
    [],
  );
  const start = useCallback(
    (_edge: RulerEdge) => {
      const state = useDawStore.getState();
      const current = resolveRulerRange(
        state.project,
        state.selection,
        state.rangeArmed,
        state.rangeDraft,
        sessionSec,
      );
      if (
        !current ||
        current.trackIds.length === 0 ||
        state.joinMutationInFlight
      )
        return false;
      snapshot.current = {
        restoreSelection: captureTimelineSelectionRestore(state),
        rangeArmed: state.rangeArmed,
        rangeDraft: state.rangeDraft,
        epoch: state.projectEpoch,
        painted: state.selection,
        moved: false,
        start: current.start,
        end: current.end,
        trackIds: current.trackIds,
      };
      return true;
    },
    [sessionSec],
  );
  const drag = useCallback(
    (edge: RulerEdge, to: { seconds: number }) => {
      const snap = snapshot.current;
      if (!snap) return;
      const state = useDawStore.getState();
      if (
        state.projectEpoch !== snap.epoch ||
        state.selection !== snap.painted ||
        state.joinMutationInFlight
      ) {
        snapshot.current = null;
        return;
      }
      const nextStart = edge === "start" ? to.seconds : snap.start;
      const nextEnd = edge === "end" ? to.seconds : snap.end;
      if (apply(nextStart, nextEnd, snap.trackIds)) {
        snap.moved = true;
        snap.painted = useDawStore.getState().selection;
      }
    },
    [apply],
  );
  const end = useCallback((_edge: RulerEdge, committed: boolean) => {
    const snap = snapshot.current;
    snapshot.current = null;
    if (committed || !snap || !snap.moved) return;
    const state = useDawStore.getState();
    if (state.projectEpoch !== snap.epoch || state.selection !== snap.painted) {
      return;
    }
    const previous = snap.restoreSelection(state);
    if (previous === undefined) return;
    state.setSelection(previous, { shownOn: ["timeline"] });
    if (snap.rangeArmed && snap.rangeDraft) state.armRange(snap.rangeDraft);
  }, []);
  return { apply, start, drag, end };
}

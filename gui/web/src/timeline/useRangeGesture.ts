import { type PointerEvent, type RefObject, useCallback, useRef } from "react";
import { makeRangeTarget } from "../edit/rangeSelection";
import { useInterruptCancel } from "../hooks/useInterruptCancel";
import { useDawStore } from "../state/dawStore";
import type { RangeDraft } from "../state/types";
import type { ProjectView, Selection } from "../types/project";
import { captureTimelineSelectionRestore } from "./captureTimelineSelectionRestore";
import { isSplitModifier } from "./useSplitAtPointer";

export type RangePoint = { clientX: number; clientY: number };
export type RangeGesture = (
  stage: "start" | "move" | "end" | "cancel",
  point: RangePoint,
  owner?: object,
) => void;

export function useRangeGesture(
  lanesRef: RefObject<HTMLDivElement | null>,
  zoom: number,
  duration: number,
  canStart?: () => boolean,
) {
  const draft = useRef<{
    owner: object | undefined;
    origin: RangePoint;
    project: ProjectView;
    restoreSelection: ReturnType<typeof captureTimelineSelectionRestore>;
    previousDraft: RangeDraft | null;
    drawing: boolean;
    epoch: number;
    painted: Selection;
    pointerId: number | null;
  } | null>(null);
  const suppressClick = useRef(false);
  const cancel = useCallback(() => {
    const active = draft.current;
    draft.current = null;
    const state = useDawStore.getState();
    if (!active?.drawing || active.painted !== state.selection) return;
    const previous = active.restoreSelection(state);
    if (previous === undefined) return;
    state.setSelection(previous, null);
    if (active.previousDraft) state.armRange(active.previousDraft);
  }, []);
  useInterruptCancel(cancel);
  const gesture = useCallback<RangeGesture>(
    (stage, point, owner) => {
      const state = useDawStore.getState();
      if (stage === "cancel") {
        if (draft.current?.owner === owner) cancel();
        return;
      }
      if (state.joinMutationInFlight) {
        cancel();
        return;
      }
      const lanes = lanesRef.current;
      if (!lanes || !state.project) return;
      if (stage === "start") {
        draft.current = {
          owner,
          origin: point,
          project: state.project,
          restoreSelection: captureTimelineSelectionRestore(state),
          previousDraft: state.rangeDraft,
          drawing: false,
          epoch: state.projectEpoch,
          painted: state.selection,
          pointerId: null,
        };
        return;
      }
      const active = draft.current;
      if (!active || active.owner !== owner) return;
      if (
        active.epoch !== state.projectEpoch ||
        (active.drawing && state.selection !== active.painted)
      ) {
        draft.current = null;
        return;
      }
      if (
        Math.hypot(
          point.clientX - active.origin.clientX,
          point.clientY - active.origin.clientY,
        ) < 4 &&
        !active.drawing
      ) {
        if (stage === "end") draft.current = null;
        return;
      }
      const rect = lanes.getBoundingClientRect();
      const start = Math.max(
        0,
        Math.min(
          duration,
          (Math.min(active.origin.clientX, point.clientX) - rect.left) / zoom,
        ),
      );
      const end = Math.max(
        0,
        Math.min(
          duration,
          (Math.max(active.origin.clientX, point.clientX) - rect.left) / zoom,
        ),
      );
      const top = Math.min(active.origin.clientY, point.clientY),
        bottom = Math.max(active.origin.clientY, point.clientY);
      const ids = [
        ...lanes.querySelectorAll<HTMLElement>(".lane-row[data-track-id]"),
      ]
        .filter((lane) => {
          const r = lane.getBoundingClientRect();
          return r.bottom > top && r.top <= bottom;
        })
        .map((lane) => lane.dataset.trackId!)
        .filter(Boolean);
      const target = makeRangeTarget(active.project, [{ start, end }], ids);
      if (target) {
        active.drawing = true;
        active.painted = { kind: "range", target };
        if (stage === "end")
          state.setSelection(active.painted, { shownOn: ["timeline"] });
        else state.setSelection(active.painted, null);
        suppressClick.current = true;
      }
      if (stage === "end") {
        draft.current = null;
        state.setRangeArmed(false);
      }
    },
    [cancel, duration, lanesRef, zoom],
  );
  return {
    gesture,
    hasActiveGesture: () => draft.current !== null,
    captureDown(this: void, event: PointerEvent<HTMLDivElement>) {
      if (canStart && !canStart()) return;
      if (isSplitModifier(event)) return;
      const state = useDawStore.getState();
      const target = event.target;
      if (!(target instanceof Element) || state.joinMutationInFlight) return;
      if (draft.current) {
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      const button = target.closest("button");
      if (
        (button && !button.matches(".clip-hit")) ||
        target.closest(
          "input,.trim-handle,.fade-corner,.seam-mark,.sys-env,.pending-overlay,.applied-tick,.applied-mute-mark",
        ) ||
        (event.pointerType !== "touch" && target.closest(".range-tab"))
      )
        return;
      if (
        !state.rangeArmed &&
        (event.pointerType === "touch" || !target.closest(".lane-seek"))
      )
        return;
      event.preventDefault();
      event.stopPropagation();
      gesture("start", event);
      const active = draft.current as { pointerId: number | null } | null;
      if (active) active.pointerId = event.pointerId;
      event.currentTarget.setPointerCapture?.(event.pointerId);
    },
    captureMove(this: void, event: PointerEvent<HTMLDivElement>) {
      if (draft.current?.pointerId === event.pointerId) gesture("move", event);
    },
    captureUp(this: void, event: PointerEvent<HTMLDivElement>) {
      if (draft.current?.pointerId === event.pointerId) {
        gesture("end", event);
        event.currentTarget.releasePointerCapture?.(event.pointerId);
      }
    },
    captureCancel(this: void, event: PointerEvent<HTMLDivElement>) {
      if (
        draft.current?.owner === undefined &&
        draft.current?.pointerId === event.pointerId
      )
        cancel();
    },
    captureLostCapture(this: void, event: PointerEvent<HTMLDivElement>) {
      if (
        event.target === event.currentTarget &&
        draft.current?.owner === undefined &&
        draft.current?.pointerId === event.pointerId
      )
        cancel();
    },
    captureClick(
      this: void,
      event: {
        preventDefault: () => void;
        stopPropagation: () => void;
      },
    ) {
      if (suppressClick.current) {
        suppressClick.current = false;
        event.preventDefault();
        event.stopPropagation();
      }
    },
  };
}

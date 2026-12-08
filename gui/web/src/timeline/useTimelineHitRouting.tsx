import "./preHoldFeedback.css";
import { useCallback, useState } from "react";
import { createPortal } from "react-dom";
import { registerCreateMenuOpener } from "../commands/createMenuHost";
import { clipBleedSession } from "../edit/clipBleedSession";
import { useDawStore } from "../state/dawStore";
import { useCoachTip } from "../system/useCoachTip";
import { useStableCallback } from "../utils/useStableCallback";
import { captureTimelineSelectionRestore } from "./captureTimelineSelectionRestore";
import { attachDragWatch } from "./dragWatch";
import type { HitPoint } from "./hitCandidates";
import {
  attachHitRouting,
  type ChooserView,
  type CreateView,
  type DetentView,
  type HitRouter,
} from "./hitRouting";
import { precisionHandoff } from "./precision/precisionController";
import { TimelineCoachHint } from "./TrimHint";
import {
  announceArmed,
  armedDetents,
  type CreateMenuPlace,
  createPlace,
  keyboardCreateAnchor,
  vibrate,
} from "./touchGrammar";

/** The routed timeline's lifecycle, selection rollback, and transient UI. */
export function useTimelineHitRouting() {
  // The routed region (marker lane plus lanes) mounts once a project loads.
  const [hitRouter, setHitRouter] = useState<HitRouter | null>(null);
  const choiceCoach = useCoachTip("holdToChoose");
  const [choiceAnchor, setChoiceAnchor] = useState<{
    anchor: { current: Element };
    point: HitPoint;
  } | null>(null);
  const onAmbiguousTap = useStableCallback(
    (element: Element, origin: HitPoint) => {
      const rect = element.getBoundingClientRect();
      setChoiceAnchor({
        anchor: { current: element },
        point: { x: origin.x - rect.left, y: origin.y - rect.top },
      });
      choiceCoach.show();
    },
  );
  const [preHold, setPreHold] = useState<HitPoint | null>(null);
  const [chooser, setChooser] = useState<ChooserView | null>(null);
  const [create, setCreate] = useState<{
    view: CreateView;
    place: CreateMenuPlace;
  } | null>(null);
  const [detent, setDetent] = useState<DetentView | null>(null);
  const hitRootRef = useCallback(
    (root: HTMLDivElement | null) => {
      if (!root) return;
      const router = attachHitRouting(root, {
        onCreate: (view) =>
          setCreate((prev) =>
            view
              ? {
                  view,
                  place:
                    prev?.view.surface === view.surface &&
                    prev.view.origin === view.origin
                      ? prev.place
                      : createPlace(view, root),
                }
              : null,
          ),
        onArm: announceArmed,
        detents: armedDetents,
        pxPerSec: () => useDawStore.getState().zoomPxPerSec,
        onDetent: (next) => {
          if (next) vibrate();
          setDetent(next);
        },
        onPreHold: setPreHold,
        onChooser: setChooser,
        onAmbiguousTap,
        onTarget: (hit) => useDawStore.getState().setSelectionHit(hit),
        precision: precisionHandoff,
        snapshot: () => {
          const state = useDawStore.getState();
          const { selectionHit } = state;
          const restoreSelection = captureTimelineSelectionRestore(state);
          const bleed = clipBleedSession.getSnapshot();
          return () => {
            const s = useDawStore.getState();
            const selection = restoreSelection(s);
            if (selection === undefined) return;
            if (s.selection !== selection)
              s.setSelection(selection, { shownOn: ["timeline"] });
            if (s.selectionHit !== selectionHit)
              s.setSelectionHit(selectionHit);
            const current = clipBleedSession.getSnapshot();
            if (bleed && current?.generation === bleed.generation)
              clipBleedSession.select(bleed.selectedKey);
          };
        },
      });
      const detachDragWatch = attachDragWatch(root, (dragging) =>
        useDawStore.getState().setTimelineDragging(dragging),
      );
      const unregisterCreate = registerCreateMenuOpener(() => {
        const anchor = keyboardCreateAnchor(root);
        return anchor
          ? router.openCreate(anchor.origin, anchor.surface)
          : false;
      });
      setHitRouter(router);
      return () => {
        unregisterCreate();
        detachDragWatch();
        router.dispose();
        setHitRouter(null);
      };
    },
    [onAmbiguousTap],
  );
  const choiceHint =
    choiceCoach.shown && choiceAnchor ? (
      <TimelineCoachHint
        {...choiceAnchor}
        hint={{
          text: choiceCoach.text,
          shown: true,
          onDismiss: choiceCoach.dismiss,
          onRelease: choiceCoach.release,
        }}
      />
    ) : null;
  const preHoldRing = preHold
    ? createPortal(
        <div
          className="timeline-prehold-ring"
          aria-hidden="true"
          style={{ left: preHold.x, top: preHold.y }}
        />,
        document.body,
      )
    : null;
  return {
    hitRootRef,
    hitRouter,
    chooser,
    create,
    detent,
    choiceHint,
    preHoldRing,
  };
}

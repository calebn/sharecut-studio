import {
  type FocusEvent,
  type MouseEvent,
  type PointerEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import {
  CHOOSER_CONTROL_ATTR,
  TARGET_ID_ATTR,
} from "../stages/edit/chooserKinds";
import { CHOOSER_MAX_CHIPS } from "../stages/edit/chooserMath";
import type { Bounds } from "../stages/edit/createMenuLayout";
import {
  CHOOSER_LIFTED_HINT,
  TargetChooser,
} from "../stages/edit/TargetChooser";
import { useDawStore } from "../state/dawStore";
import { useTopLayerPanel } from "../ui/useTopLayerPanel";
import { chooserTargetsOf } from "./chooserTargets";
import type { ChooserView, HitRouter } from "./hitRouting";
import { Scrim } from "./TimelineCreateMenu";

export interface TimelineChooserProps {
  view: ChooserView;
  router: HitRouter;
  /** The timeline's visible box; the fan stays inside it. */
  bounds: Bounds;
}

function announcement(total: number): string {
  return total > CHOOSER_MAX_CHIPS
    ? `${total} targets here, use More targets for the rest`
    : `${total} targets here`;
}

function isChooserControl(target: EventTarget | null): boolean {
  return (
    target instanceof Element &&
    target.closest(`[${CHOOSER_CONTROL_ATTR}]`) !== null
  );
}

function chipId(target: EventTarget | null): string | null {
  return target instanceof Element
    ? (target.closest(`[${TARGET_ID_ATTR}]`)?.getAttribute(TARGET_ID_ATTR) ??
        null)
    : null;
}

/**
 * The host of the touch target chooser in the timeline (#2294 S7b W4): the
 * leaf (`stages/edit/TargetChooser`) draws and positions the chips; this puts
 * it in the top layer over a scrim, announces it, maps the router's hits to
 * its targets and a picked chip back to `router.choose`. `hitRouting` owns the
 * gesture and reports the chip under a sliding finger as `view.over`. After a
 * lift that picks nothing the leaf shows "Tap an item, or tap away", and this
 * host speaks it once per open.
 */
export function TimelineChooser({
  view,
  router,
  bounds,
}: TimelineChooserProps) {
  const { ref: topLayerRef, popover } = useTopLayerPanel();
  // The leaf mounts once the layer element exists; it reads the root font and
  // `--touch-min` as it mounts.
  const [layer, setLayer] = useState<HTMLElement | null>(null);
  const attachLayer = useCallback(
    (el: HTMLDivElement | null) => {
      setLayer(el);
      return topLayerRef(el);
    },
    [topLayerRef],
  );
  const targets = useMemo(() => chooserTargetsOf(view.hits), [view.hits]);
  const total = targets.length;
  useEffect(() => {
    useDawStore
      .getState()
      .announceStatus(announcement(total), { toast: false });
  }, [total]);

  const hostRef = useRef<HTMLDivElement | null>(null);
  const [focused, setFocused] = useState<string | null>(null);
  const openFocus = useRef<string | null>(null);
  const [focusMoved, setFocusMoved] = useState(false);
  const pointerType = useRef("");
  const pressedChipId = useRef<string | null>(null);
  const clearTimer = useRef<number | null>(null);
  const pickType = useRef("virtual");
  const clearPointerType = useCallback(() => {
    if (clearTimer.current !== null) {
      window.clearTimeout(clearTimer.current);
      clearTimer.current = null;
    }
    pointerType.current = "";
    pressedChipId.current = null;
  }, []);
  useEffect(() => {
    const onWindowPointerUp = (e: globalThis.PointerEvent) => {
      if (pressedChipId.current === null) {
        clearPointerType();
        return;
      }
      const hit =
        typeof document.elementFromPoint === "function"
          ? document.elementFromPoint(e.clientX, e.clientY)
          : null;
      const liftedTarget =
        hit !== null
          ? hit
          : e.clientX !== 0 || e.clientY !== 0
            ? null
            : e.target;
      const liftedOnSameChip =
        liftedTarget instanceof Node &&
        Boolean(hostRef.current?.contains(liftedTarget)) &&
        chipId(liftedTarget) === pressedChipId.current;
      if (!liftedOnSameChip) {
        clearPointerType();
        return;
      }
      if (clearTimer.current !== null) {
        window.clearTimeout(clearTimer.current);
      }
      clearTimer.current = window.setTimeout(clearPointerType, 0);
    };
    window.addEventListener("pointerup", onWindowPointerUp, true);
    window.addEventListener("pointercancel", clearPointerType, true);
    return () => {
      window.removeEventListener("pointerup", onWindowPointerUp, true);
      window.removeEventListener("pointercancel", clearPointerType, true);
      clearPointerType();
    };
  }, [clearPointerType]);
  const onPointerDownCapture = (e: PointerEvent<HTMLDivElement>) => {
    clearPointerType();
    const id = chipId(e.target);
    if (id !== null && (e.pointerType !== "mouse" || e.button === 0)) {
      pointerType.current = e.pointerType;
      pressedChipId.current = id;
    }
    // No compatibility mousedown: it would land on the timeline once the
    // chooser unmounts and pull focus off the picked target.
    if (id !== null || isChooserControl(e.target)) e.preventDefault();
  };
  const onClickCapture = (e: MouseEvent<HTMLDivElement>) => {
    const activePointerType = pointerType.current;
    clearPointerType();
    pickType.current =
      e.detail === 0 || activePointerType === ""
        ? "virtual"
        : activePointerType;
  };
  const onFocus = (e: FocusEvent<HTMLDivElement>) => {
    const id = chipId(e.target);
    setFocused(id);
    if (id === null) {
      if (isChooserControl(e.target)) setFocusMoved(true);
      return;
    }
    // The chip useMenuKeyboard focused as the fan opened is the anchor; leaving
    // it latches for this open, even if keys later return to it.
    if (openFocus.current === null) openFocus.current = id;
    else if (id !== openFocus.current) setFocusMoved(true);
  };
  // A finger never moves focus in the fan; only keys or assistive technology do,
  // and then the focused chip is the active one.
  const lifted = !view.fingerDown && view.over === null && !focusMoved;
  const over =
    view.over !== null
      ? String(view.over)
      : lifted || !focusMoved
        ? null
        : focused;
  const spoke = useRef(false);
  useEffect(() => {
    if (!lifted || spoke.current) return;
    spoke.current = true;
    useDawStore
      .getState()
      .announceStatus(CHOOSER_LIFTED_HINT, { toast: false });
  }, [lifted]);
  const onPick = useCallback(
    (id: string) => router.choose(Number(id), pickType.current),
    [router],
  );

  return createPortal(
    <div ref={attachLayer} popover={popover} className="timeline-chooser-layer">
      <Scrim router={router} phone={false} />
      <div
        ref={hostRef}
        className="timeline-chooser-host"
        onPointerDownCapture={onPointerDownCapture}
        onPointerCancelCapture={clearPointerType}
        onClickCapture={onClickCapture}
        onFocus={onFocus}
      >
        {layer ? (
          <TargetChooser
            targets={targets}
            anchor={view.origin}
            bounds={bounds}
            over={over}
            lifted={lifted}
            fingerDown={view.fingerDown}
            onPick={onPick}
            onCancel={router.close}
          />
        ) : null}
      </div>
    </div>,
    document.body,
  );
}

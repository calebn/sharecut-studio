/**
 * Routes timeline `pointerdown` through the hit resolver (#1051). When the
 * pointer lands on a marked target and more than one target is in reach, the
 * resolver's winner gets the press instead of whatever CSS painted on top:
 * the original event stops at the document and an identical press is
 * replayed on the winner, so its own handlers (capture, drag, commit) run
 * unchanged. One target in reach, or a press on a plain surface, passes
 * through untouched.
 *
 * Every touch on a target or surface follows
 * the touch input grammar (`inputContract.ts`). It is handed to the press
 * layer (`useTouchPress`) and reaches no target while it decides:
 * - One finger moving scrolls: the browser takes it, it ends in
 *   pointercancel, and nothing is edited, selected target or not.
 * - A release within the slop is a tap. On a target it is replayed on the
 *   winner at once: the browser's own click comes after the pointer is no
 *   longer live, and an owner that captures it would refuse it. From a bare
 *   surface to a nearby mark it opens the mark from the browser's own click.
 * - A long press (the layer calls `longPress`) over 2+ targets opens the
 *   chooser. Over one target it arms it, if the contract lets it drag, or
 *   selects it. A clip body under the finger is that one target when no
 *   other is in reach. Over no target it opens the create menu.
 * - Only an armed target drags, and only along its own axes. It drags from
 *   where it is, with a brief detent at each soft boundary (`dragDetent.ts`),
 *   and lifting commits it.
 * The chooser's chips commit a pick the same way, or arm by replaying the
 * press and forwarding the drag, on the real target. A finger on a chip grabs
 * it only by sliding along the target's drag axis once the chip is armed;
 * resting never grabs (`chipGesture.ts`).
 *
 * Pinch never edits: the moment a second finger lands after one that began on
 * the timeline, on a chooser chip, on a create item or on the Inspector sheet,
 * anywhere on the page, every
 * pointer's uncommitted action (an armed drag, trim, fade, chip grab, range,
 * create menu or a press still deciding) gets a `pointercancel`, which each
 * owner already treats as "drop the draft, save nothing", and the selection
 * goes back to what it was before the first press. Until every pointer lifts,
 * their pointer events stop here, so the pinch or pan (touch events) owns them.
 */

import { HANDLE_DRAG_MIN_PX, TOUCH_SLOP_PX } from "../hooks/gestureConstants";
import {
  CHOOSER_CONTROL_ATTR,
  TARGET_ID_ATTR,
} from "../stages/edit/chooserKinds";
import { PHONE_SHEET_CLASS } from "../ui/compactSheet";
import { type HitPoint, pointOf, travel } from "./hitCandidates";
import { createHitClickGate } from "./hitClickGate";
import {
  activateChosenTarget,
  grabTarget,
  resolvePressTargets,
  targetOf,
} from "./hitGrabActions";
import {
  applyLongPress,
  grabChooserChip,
  moveCreateMenu,
  moveOpenChooser,
  openCreateMenu,
  type PickerContext,
  pressOpenChooser,
  releaseCreateMenu,
  releaseOpenChooser,
} from "./hitPickerState";
import { isReplayed, replayPointer } from "./hitReplay";
import {
  cancelActivePhase,
  handleTimelineContextMenu,
  handleTimelineDoubleClick,
  moveGrabbedPhase,
  movePressingPhase,
  type PhaseDeps,
  releaseGrabbedPhase,
  releasePressingPhase,
  yieldGestureToMultiTouch,
} from "./hitRoutingPhase";
import {
  type ChooserView,
  type CreateView,
  type HitRouter,
  type HitRoutingOptions,
  IDLE,
  type MultiTouch,
  type Phase,
} from "./hitRoutingTypes";
import { beginPreHold } from "./preHoldFeedback";

export type {
  ArmedTarget,
  ChooserView,
  CreateView,
  DetentView,
  HitRouter,
  HitRoutingOptions,
  PrecisionHandoff,
  RoutedTarget,
} from "./hitRoutingTypes";

/** Marks a create menu item so the router can find it under a finger. */
export const CREATE_ITEM_ATTR = "data-create-item";
/** Set on a target while it is armed, for its armed look. */
export const ARMED_ATTR = "data-hit-armed";

/**
 * Installs the router on `root` (the marker lane plus the lanes). Listens at
 * the document in the capture phase so a routed press never reaches React.
 */
export function attachHitRouting(
  root: Element,
  options: HitRoutingOptions = {},
): HitRouter {
  const doc = root.ownerDocument;
  // The whole timeline, ruler and headers included: a pinch can start there.
  const scope = root.closest(".timeline-scroll") ?? root;
  /**
   * A finger here counts toward a pinch: on the timeline, a chip, a menu item
   * or the Inspector sheet. Two fingers never edit, so a finger resting on the sheet
   * is a first finger for a second one landing on a target.
   */
  const ownsTouch = (target: Node) =>
    scope.contains(target) ||
    root.contains(target) ||
    (target instanceof Element &&
      target.closest(
        `[${TARGET_ID_ATTR}],[${CHOOSER_CONTROL_ATTR}],[${CREATE_ITEM_ATTR}],.${PHONE_SHEET_CLASS}`,
      ) != null);
  let phase: Phase = IDLE;
  const gesture: MultiTouch = {
    pointers: new Map(),
    multi: false,
    restore: null,
  };
  const clickGate = createHitClickGate(CREATE_ITEM_ATTR);
  /** The last real press, the source for a pick made on a chip. */
  let lastDown: PointerEvent | null = null;

  // Registered for the router's lifetime, not per gesture: WebKit only lets a
  // touch listener cancel scrolling if it was there when the touch began.
  const onTouchMove = (event: TouchEvent) => {
    const owned =
      phase.kind === "open" ||
      phase.kind === "grabbed" ||
      phase.kind === "precision" ||
      (phase.kind === "create" && phase.view.fingerDown) ||
      (phase.kind === "routed" && phase.touch);
    if (owned && event.cancelable) event.preventDefault();
  };
  const touchOptions = { passive: false };
  root.addEventListener(
    "touchmove",
    onTouchMove as EventListener,
    touchOptions,
  );

  const emit = (view: ChooserView | null) => options.onChooser?.(view);
  const emitCreate = (view: CreateView | null) => options.onCreate?.(view);
  const setPhase = (next: Phase) => {
    if (phase.kind === "pressing") phase.stopPreHold?.();
    if (phase.kind === "open") {
      for (const timer of phase.timers) clearTimeout(timer);
      if (next.kind !== "open") emit(null);
    }
    if (phase.kind === "create" && next.kind !== "create") emitCreate(null);
    if (phase.kind === "grabbed" && next !== phase) {
      phase.element.removeAttribute(ARMED_ATTR);
      if (phase.detents?.held) options.onDetent?.(null);
      options.onArm?.(null);
    }
    if (phase.kind === "precision" && next !== phase) {
      options.precision?.cancel();
    }
    phase = next;
  };
  const report = (element: Element | null) =>
    options.onTarget?.(targetOf(element));
  const stop = (event: Event) => {
    event.stopPropagation();
    if (event.cancelable) event.preventDefault();
  };

  /** The deferred press, if the finger stayed within the slop. */
  const settle = () => {
    if (phase.kind !== "pressing") return null;
    const press = phase;
    setPhase(IDLE);
    return travel(press.at, press.origin) <= TOUCH_SLOP_PX ? press : null;
  };

  const grab = (
    element: Element,
    source: PointerEvent,
    target: HitPoint,
    finger: HitPoint,
    at: HitPoint = finger,
    opts?: { usePrecision?: boolean; quiet?: boolean },
  ) =>
    grabTarget(
      { armedAttr: ARMED_ATTR, options, setPhase, report },
      element,
      source,
      target,
      finger,
      at,
      opts,
    );

  const picker: PickerContext = {
    doc,
    createItemAttr: CREATE_ITEM_ATTR,
    clickGate,
    getPhase: () => phase,
    setPhase,
    emitChooser: emit,
    emitCreate,
    stop,
    choose: (index, pointerType) => router.choose(index, pointerType),
    grabChip: (index, source, anchor, at) =>
      grabChooserChip(picker, index, source, anchor, at, grab),
  };

  const phaseDeps: PhaseDeps = {
    root,
    options,
    clickGate,
    getPhase: () => phase,
    setPhase,
    settle,
    report,
    stop,
    grab,
    openCreate: (origin, surface) => router.openCreate(origin, surface),
  };

  const onDown = (event: PointerEvent) => {
    if (isReplayed(event)) return;
    lastDown = event;
    if (
      phase.kind === "open" &&
      !phase.view.fingerDown &&
      event.pointerType !== "mouse"
    ) {
      pressOpenChooser(picker, phase, event);
      return;
    }
    if (phase.kind !== "idle" || !(event.target instanceof Element)) {
      return;
    }
    // Only the primary button routes: a right press is the context menu's, and
    // replaying it as a left press would start a drag (#1793).
    if (event.pointerType === "mouse" && event.button !== 0) return;
    if (!root.contains(event.target)) return;
    const origin = pointOf(event);
    const resolved = resolvePressTargets(
      root,
      origin,
      event.pointerType,
      event.target,
    );
    if (!resolved) return;
    const { hit, hits, winner, tap } = resolved;
    const touch = event.pointerType === "touch";
    // One finger moving never edits: every touch, on a selected target too,
    // waits for the press layer, which arms only on a long press. An armed
    // Select range is the one mode that owns its touches.
    if (touch && !event.target.closest("[data-range-armed]")) {
      const preHold = hits.length >= 2 ? options.onPreHold : undefined;
      phase = {
        kind: "pressing",
        down: event,
        origin,
        at: origin,
        hits,
        stopPreHold: beginPreHold(scope, origin, preHold),
        scrolling: false,
        winner,
        tap,
      };
      return;
    }
    report(winner);
    if (hits.length < 2 || winner === event.target || winner === hit) return;
    stop(event);
    phase = {
      kind: "routed",
      pointerId: event.pointerId,
      element: winner,
      origin,
      moved: false,
      touch,
    };
    replayPointer("pointerdown", winner, event);
  };

  const onContextMenu = (event: MouseEvent) => {
    if ((event as PointerEvent).pointerType === "touch") return;
    handleTimelineContextMenu(phaseDeps, event);
  };

  const onMove = (event: PointerEvent) => {
    if (isReplayed(event)) return;
    const at = pointOf(event);
    switch (phase.kind) {
      case "pressing":
        movePressingPhase(phaseDeps, phase, event, at);
        return;
      case "open":
        moveOpenChooser(picker, phase, event, at);
        return;
      case "create":
        moveCreateMenu(picker, phase, event, at);
        return;
      case "grabbed":
        moveGrabbedPhase(phaseDeps, phase, event, at);
        return;
      case "precision":
        if (event.pointerId !== phase.pointerId) return;
        stop(event);
        options.precision?.move(event);
        return;
      case "routed":
        if (
          event.pointerId === phase.pointerId &&
          travel(at, phase.origin) >= HANDLE_DRAG_MIN_PX
        ) {
          phase.moved = true;
        }
        return;
      default:
    }
  };

  const onUp = (event: PointerEvent) => {
    if (isReplayed(event)) return;
    const at = pointOf(event);
    switch (phase.kind) {
      case "pressing":
        releasePressingPhase(phaseDeps, phase, event, at);
        return;
      case "open":
        releaseOpenChooser(picker, phase, event, at, lastDown);
        return;
      case "create":
        releaseCreateMenu(picker, phase, event, at);
        return;
      case "grabbed":
        releaseGrabbedPhase(phaseDeps, phase, event, at);
        return;
      case "precision":
        if (event.pointerId !== phase.pointerId) return;
        stop(event);
        clickGate.openGhostWindow();
        phase = IDLE;
        options.precision?.up(event);
        return;
      case "routed": {
        if (event.pointerId !== phase.pointerId) return;
        const { element, moved } = phase;
        setPhase(IDLE);
        clickGate.replaceClick(element, event, at, !moved);
        return;
      }
      default:
    }
  };

  const onCancel = (event: PointerEvent) => {
    if (isReplayed(event)) return;
    cancelActivePhase(phaseDeps, event);
  };

  const onClick = (event: MouseEvent) => clickGate.handleClick(event);
  const onDoubleClick = (event: MouseEvent) =>
    handleTimelineDoubleClick(root, event);

  /** Routes every pointer event, applying the multi-pointer rule first. */
  const guard =
    (
      type: "down" | "move" | "up" | "cancel",
      route: (e: PointerEvent) => void,
    ) =>
    (event: PointerEvent) => {
      if (isReplayed(event)) return;
      const { pointers } = gesture;
      // A fresh press anywhere has its own click: the window only swallows
      // the click of the finger that just lifted, which comes before it.
      if (type === "down" && pointers.size === 0 && !gesture.multi) {
        clickGate.resetOnFreshDown();
      }
      if (
        type === "down" &&
        event.pointerType === "touch" &&
        event.target instanceof Node &&
        ownsTouch(event.target)
      ) {
        if (pointers.size === 0) gesture.restore = options.snapshot?.() ?? null;
        else if (!gesture.multi) yieldGestureToMultiTouch(phaseDeps, gesture);
        pointers.set(event.pointerId, event);
      } else if (
        type === "down" &&
        event.pointerType === "touch" &&
        pointers.size > 0 &&
        !pointers.has(event.pointerId) &&
        !gesture.multi
      ) {
        // A second finger off the timeline (on the create menu's scrim, a
        // sheet) still cancels what the first one is doing there.
        yieldGestureToMultiTouch(phaseDeps, gesture);
      }
      if (gesture.multi && pointers.has(event.pointerId)) {
        event.stopImmediatePropagation();
        if (event.cancelable) event.preventDefault();
        if (type === "up" || type === "cancel") {
          pointers.delete(event.pointerId);
          if (pointers.size === 0) {
            gesture.multi = false;
            clickGate.openGhostWindow();
          }
        }
        return;
      }
      if (type === "up" || type === "cancel") {
        pointers.delete(event.pointerId);
        if (pointers.size === 0) gesture.restore = null;
      }
      route(event);
    };

  const cancel = guard("cancel", onCancel);
  const listeners = [
    ["pointerdown", guard("down", onDown)],
    ["pointermove", guard("move", onMove)],
    ["pointerup", guard("up", onUp)],
    ["pointercancel", cancel],
    ["click", onClick],
    ["dblclick", onDoubleClick],
    ["contextmenu", onContextMenu],
  ] as const;
  for (const [type, listener] of listeners) {
    doc.addEventListener(type, listener as EventListener, true);
  }

  const router: HitRouter = {
    dispose() {
      clickGate.cancelClicks();
      setPhase(IDLE);
      root.removeEventListener("touchmove", onTouchMove as EventListener);
      for (const [type, listener] of listeners) {
        doc.removeEventListener(type, listener as EventListener, true);
      }
    },
    claimsClick: (event) => clickGate.claimsClick(event),
    defers(down) {
      return phase.kind === "pressing" && phase.down === down;
    },
    cancelPress(down) {
      if (gesture.pointers.get(down.pointerId) === down) cancel(down);
    },
    longPress() {
      const press = settle();
      if (!press) return;
      applyLongPress(picker, press, report, grab);
    },
    choose(index, pointerType) {
      if (phase.kind !== "open") return;
      const hit = phase.view.hits[index];
      if (!hit) return;
      setPhase(IDLE);
      const { element, candidate } = hit;
      report(element);
      const at = { x: candidate.x, y: candidate.y };
      const pointer =
        pointerType === "touch" ||
        pointerType === "mouse" ||
        pointerType === "pen";
      activateChosenTarget(element, lastDown, pointer, clickGate, at);
    },
    openCreate: (origin, surface) => openCreateMenu(picker, origin, surface),
    close() {
      if (phase.kind !== "open" && phase.kind !== "create") return;
      setPhase(IDLE);
      // A tap outside closes on its press; its click must not reach whatever
      // the chooser or menu was covering.
      clickGate.openGhostWindow();
    },
    disarm(element) {
      if (phase.kind === "grabbed" && phase.element === element) setPhase(IDLE);
    },
  };
  return router;
}

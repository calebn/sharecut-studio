import { HANDLE_DRAG_MIN_PX, TOUCH_SLOP_PX } from "../hooks/gestureConstants";
import { type HitPoint, travel } from "./hitCandidates";
import type { HitClickGate } from "./hitClickGate";
import { driveArmed } from "./hitGrabActions";
import { replayDoubleClick, replayPointer } from "./hitReplay";
import {
  type GrabbedPhase,
  type HitRoutingOptions,
  IDLE,
  type MultiTouch,
  type Phase,
  type PressingPhase,
} from "./hitRoutingTypes";
import { closestHitSurface, closestHitTarget } from "./hitTargets";
import { bodyBehind, takesQuickDrag } from "./preHoldFeedback";

export interface PhaseDeps {
  root: Element;
  options: HitRoutingOptions;
  clickGate: HitClickGate;
  getPhase: () => Phase;
  setPhase: (next: Phase) => void;
  settle: () => PressingPhase | null;
  report: (element: Element | null) => void;
  stop: (event: Event) => void;
  grab: (
    element: Element,
    source: PointerEvent,
    target: HitPoint,
    finger: HitPoint,
    at?: HitPoint,
    opts?: { usePrecision?: boolean; quiet?: boolean },
  ) => void;
  openCreate: (origin: HitPoint, surface: Element) => boolean;
}

export function movePressingPhase(
  deps: PhaseDeps,
  phase: PressingPhase,
  event: PointerEvent,
  at: HitPoint,
): void {
  if (event.pointerId !== phase.down.pointerId) return;
  phase.at = at;
  if (phase.scrolling || travel(at, phase.origin) <= TOUCH_SLOP_PX) return;
  const { down, origin } = phase;
  const strip =
    down.target instanceof Element ? closestHitTarget(down.target) : null;
  const sideways = Math.abs(at.x - origin.x) > Math.abs(at.y - origin.y);
  if (!strip || !takesQuickDrag(strip) || !sideways) {
    phase.scrolling = true;
    phase.stopPreHold?.();
    return;
  }
  deps.setPhase(IDLE);
  deps.grab(strip, down, origin, origin, at, {
    usePrecision: false,
    quiet: true,
  });
}

export function releasePressingPhase(
  deps: PhaseDeps,
  phase: PressingPhase,
  event: PointerEvent,
  at: HitPoint,
): void {
  if (event.pointerId !== phase.down.pointerId) return;
  // A tap, replayed while the pointer is live. The press layer stops
  // the browser's own click, so no target sees two.
  phase.at = at;
  const press = deps.settle();
  if (!press) return;
  const { tap, winner, down, origin } = press;
  deps.report(tap);
  // Reserve the cue before replaying the tap, which may raise another
  // first-use tip (for example, Trim). The ordinary tap remains intact.
  if (press.hits.length >= 2) deps.options.onAmbiguousTap?.(tap, origin);
  if (tap !== winner) {
    deps.clickGate.scheduleRedirect(tap, event, origin);
    return;
  }
  replayPointer("pointerdown", tap, down, origin);
  replayPointer("pointerup", tap, event, origin);
  deps.clickGate.deferClick(tap, event, origin);
}

export function moveGrabbedPhase(
  deps: PhaseDeps,
  phase: GrabbedPhase,
  event: PointerEvent,
  at: HitPoint,
): void {
  if (event.pointerId !== phase.pointerId) return;
  deps.stop(event);
  if (travel(at, phase.origin) >= HANDLE_DRAG_MIN_PX) phase.moved = true;
  phase.at = driveArmed(phase, at, deps.options.onDetent);
  replayPointer("pointermove", phase.element, event, phase.at);
}

export function releaseGrabbedPhase(
  deps: PhaseDeps,
  phase: GrabbedPhase,
  event: PointerEvent,
  at: HitPoint,
): void {
  if (event.pointerId !== phase.pointerId) return;
  deps.stop(event);
  const to = driveArmed(phase, at, deps.options.onDetent);
  deps.setPhase(IDLE);
  replayPointer("pointerup", phase.element, event, to);
  // A hold released where it started is a slow tap.
  deps.clickGate.replaceClick(phase.element, event, to, !phase.moved);
}

export function cancelActivePhase(deps: PhaseDeps, event: PointerEvent): void {
  // Cancels without a pointer type are not the browser's.
  if (!event.pointerType) return;
  deps.clickGate.cancelClicks(event.pointerId);
  const phase = deps.getPhase();
  if (phase.kind === "grabbed" && phase.pointerId === event.pointerId) {
    const { element } = phase;
    deps.setPhase(IDLE);
    replayPointer("pointercancel", element, event);
    return;
  }
  const pointerId =
    phase.kind === "pressing"
      ? phase.down.pointerId
      : phase.kind === "idle"
        ? null
        : phase.pointerId;
  if (pointerId === event.pointerId) deps.setPhase(IDLE);
}

/**
 * A second finger landed while one was down: every pointer's uncommitted
 * action is cancelled and rolled back, and the pinch or pan (touch events,
 * `timelineZoomGestures.ts`) owns them all until the last one lifts.
 */
export function yieldGestureToMultiTouch(
  deps: PhaseDeps,
  gesture: MultiTouch,
): void {
  deps.clickGate.cancelClicks();
  const owned = deps.getPhase();
  deps.setPhase(IDLE);
  gesture.multi = true;
  deps.clickGate.suppressUntilAllLift();
  for (const [pointerId, down] of gesture.pointers) {
    // Each owner cancels on its own pointer's pointercancel, without saving:
    // whatever the finger pressed, and a target the router replayed it on.
    const owners = new Set<Element>();
    if (down.target instanceof Element) owners.add(down.target);
    if (
      (owned.kind === "routed" || owned.kind === "grabbed") &&
      owned.pointerId === pointerId
    ) {
      owners.add(owned.element);
    }
    for (const owner of owners) replayPointer("pointercancel", owner, down);
  }
  gesture.restore?.();
  gesture.restore = null;
}

/**
 * The create menu's pointer and keyboard twin (#1793): a right click, the Menu
 * key or Shift+F10 on a target or lane opens it where a long press on empty
 * space does on touch.
 */
export function handleTimelineContextMenu(
  deps: PhaseDeps,
  event: MouseEvent,
): void {
  const { target } = event;
  if (!(target instanceof Element)) return;
  const phase = deps.getPhase();
  // A key press carries no pointer position.
  const keyed = event.clientX === 0 && event.clientY === 0;
  // The key route opens the menu on keydown; the native menu that key press
  // would raise next must not cover it, wherever focus sits.
  if (phase.kind === "create" && keyed) {
    event.preventDefault();
    return;
  }
  if (!deps.root.contains(target)) return;
  // A right click on the timeline while a menu is open moves the menu.
  if (phase.kind !== "idle" && phase.kind !== "create") return;
  if (!closestHitTarget(target) && !closestHitSurface(target)) return;
  event.preventDefault();
  // A key press has no pointer position: use the focused target's.
  const box = keyed ? target.getBoundingClientRect() : null;
  deps.openCreate(
    box
      ? { x: box.left + box.width / 2, y: box.top + box.height / 2 }
      : { x: event.clientX, y: event.clientY },
    target,
  );
}

export function handleTimelineDoubleClick(
  root: Element,
  event: MouseEvent,
): void {
  const { target } = event;
  if (!(target instanceof Element) || !root.contains(target)) return;
  const strip = closestHitTarget(target);
  const body =
    strip && bodyBehind(strip, { x: event.clientX, y: event.clientY });
  if (!body) return;
  event.stopPropagation();
  replayDoubleClick(body, event);
}

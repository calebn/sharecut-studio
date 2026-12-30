import { HANDLE_DRAG_MIN_PX } from "../hooks/gestureConstants";
import { boundaryX, detentMove, startDetents } from "./dragDetent";
import { type HitPoint, travel } from "./hitCandidates";
import type { HitClickGate } from "./hitClickGate";
import { replayPointer } from "./hitReplay";
import type {
  GrabbedPhase,
  HitRoutingOptions,
  Phase,
  RoutedTarget,
} from "./hitRoutingTypes";
import {
  closestHitSurface,
  closestHitTarget,
  FIXED_ATTR,
  hitSpanSec,
  hitTimeSec,
  ownsTap,
  type ResolvedHit,
  resolveHits,
  surfaceTapTarget,
} from "./hitTargets";
import {
  HIT_KINDS,
  type HitKind,
  isHitKind,
  longPressAction,
  needsDirectHit,
} from "./inputContract";
import { bodyBehind } from "./preHoldFeedback";

export function selectsOnLongPress(element: Element, kind: HitKind): boolean {
  return longPressAction(kind) === "select" || element.hasAttribute(FIXED_ATTR);
}

function isBody(element: Element): boolean {
  const kind = element.getAttribute("data-hit-kind");
  return isHitKind(kind) && HIT_KINDS[kind].body;
}

export function targetOf(element: Element | null): RoutedTarget | null {
  const kind = element?.getAttribute("data-hit-kind");
  return element && isHitKind(kind)
    ? { kind, id: element.getAttribute("data-hit-id") ?? "" }
    : null;
}

export interface PressTargets {
  hit: Element | null;
  hits: ResolvedHit[];
  winner: Element;
  tap: Element;
}

/**
 * Resolves the target hits, primary winner, and tap recipient for a press at
 * `origin` on `target`, or `null` when the target is outside hit surfaces.
 */
export function resolvePressTargets(
  root: Element,
  origin: HitPoint,
  pointerType: string,
  target: Element,
): PressTargets | null {
  const hit = closestHitTarget(target);
  if (!hit && !closestHitSurface(target)) return null;
  const hits = resolveHits(root, origin, pointerType, hit);
  const directKind = targetOf(hit)?.kind;
  // A target with no box yet is ranked nowhere, so the press stays its own.
  const winner =
    (hit && bodyBehind(hit, origin)) ||
    (hit && !isBody(hit) && !(directKind && needsDirectHit(directKind))
      ? (hits[0]?.element ?? hit)
      : (hit ?? target));
  const tap =
    !hit && !ownsTap(target)
      ? (surfaceTapTarget(root, origin) ?? winner)
      : winner;
  return { hit, hits, winner, tap };
}

/**
 * Where an armed target goes for a finger at `at`: along its own axes
 * only, and held at a soft boundary until pushed past it.
 */
export function driveArmed(
  armed: GrabbedPhase,
  at: HitPoint,
  onDetent?: HitRoutingOptions["onDetent"],
): HitPoint {
  const wantX = at.x + armed.offset.x;
  const y = armed.axis === "x" ? armed.from.y : at.y + armed.offset.y;
  if (!armed.detents) return { x: wantX, y };
  const step = detentMove(armed.detents, wantX);
  if (step.caught) {
    onDetent?.({
      x: boundaryX(armed.detents, step.caught),
      boundary: step.caught,
    });
  } else if (step.released) {
    onDetent?.(null);
  }
  return { x: step.x, y };
}

export interface GrabTargetDeps {
  armedAttr: string;
  options: HitRoutingOptions;
  setPhase: (next: Phase) => void;
  report: (element: Element | null) => void;
}

/**
 * Arms `element`: presses it at `target`; the finger, which pressed at
 * `finger`, drives it from `offset` away along the target's own axes. A
 * finger already at `at` moves it there.
 */
export function grabTarget(
  deps: GrabTargetDeps,
  element: Element,
  source: PointerEvent,
  target: HitPoint,
  finger: HitPoint,
  at: HitPoint = finger,
  { usePrecision = true, quiet = false } = {},
): void {
  const { armedAttr, options, setPhase, report } = deps;
  if (usePrecision && options.precision?.arm(element, source)) {
    setPhase({ kind: "precision", pointerId: source.pointerId });
    report(element);
    return;
  }
  const offset = { x: target.x - finger.x, y: target.y - finger.y };
  const moved = travel(at, finger) >= HANDLE_DRAG_MIN_PX;
  const routed = targetOf(element);
  const sec = hitTimeSec(element);
  const boundaries =
    routed && Number.isFinite(sec)
      ? (options.detents?.(routed, sec) ?? [])
      : [];
  const pxPerSec = options.pxPerSec?.() ?? 0;
  const span = hitSpanSec(element);
  const armed: GrabbedPhase = {
    kind: "grabbed",
    pointerId: source.pointerId,
    element,
    offset,
    origin: finger,
    moved,
    axis: routed ? HIT_KINDS[routed.kind].axis : "xy",
    from: target,
    at: target,
    detents:
      boundaries.length > 0 && pxPerSec > 0
        ? startDetents(
            sec,
            target.x,
            pxPerSec,
            boundaries,
            // A body is held where the finger is, away from its start.
            span > 0
              ? { span, anchorX: element.getBoundingClientRect().left }
              : undefined,
          )
        : null,
  };
  setPhase(armed);
  element.setAttribute(armedAttr, "");
  if (routed) {
    options.onArm?.({
      ...routed,
      axis: armed.axis,
      quiet: quiet || undefined,
    });
  }
  report(element);
  replayPointer("pointerdown", element, source, target);
  if (moved) {
    armed.at = driveArmed(armed, at, options.onDetent);
    replayPointer("pointermove", element, source, armed.at);
  }
}

/**
 * Activates a chosen target: replays a tap when picked by pointer, or invokes
 * native/keyboard activation and moves focus to the chosen element.
 */
export function activateChosenTarget(
  element: Element,
  lastDown: PointerEvent | null,
  isPointer: boolean,
  clickGate: HitClickGate,
  at: HitPoint,
): void {
  if (isPointer && lastDown) {
    clickGate.tapOn(element, lastDown, lastDown, at);
  } else if (element instanceof HTMLElement) {
    element.click();
  } else {
    element.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "Enter",
        bubbles: true,
        cancelable: true,
      }),
    );
  }
  if (element instanceof HTMLElement || element instanceof SVGElement) {
    element.focus({ preventScroll: true });
  }
}

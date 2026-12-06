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

import type { SoftBoundary } from "../edit/nudgeBoundaries";
import {
  CHIP_SETTLE_MS,
  GHOST_CLICK_MS,
  HANDLE_DRAG_MIN_PX,
  TOUCH_SLOP_PX,
} from "../hooks/gestureConstants";
import {
  CHOOSER_CONTROL_ATTR,
  TARGET_ID_ATTR,
} from "../stages/edit/chooserKinds";
import { PHONE_SHEET_CLASS } from "../ui/compactSheet";
import {
  AWAY,
  allowsGhostPickerClick,
  type ChipFinger,
  chooserItemAt,
  type GhostPickerScope,
  isArmed,
  moveOnChips,
  pressChip,
  releasedChooser,
} from "./chipGesture";
import {
  boundaryX,
  type DetentTrack,
  detentMove,
  startDetents,
} from "./dragDetent";
import { type HitPoint, pointOf, travel } from "./hitCandidates";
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
  type DragAxis,
  HIT_KINDS,
  type HitKind,
  isHitKind,
  longPressAction,
  needsDirectHit,
} from "./inputContract";
import { beginPreHold } from "./preHoldFeedback";

const replayed = new WeakSet<Event>();

/** True for an event this module dispatched. */
export function isReplayed(event: Event): boolean {
  return replayed.has(event);
}

function selectsOnLongPress(element: Element, kind: HitKind): boolean {
  return longPressAction(kind) === "select" || element.hasAttribute(FIXED_ATTR);
}

/** Whether a drag may start on this press: a touch only after the router armed the target and replayed it. */
export function dragMayStart(event: {
  pointerType: string;
  nativeEvent: Event;
}): boolean {
  return event.pointerType !== "touch" || replayed.has(event.nativeEvent);
}

function isBody(element: Element): boolean {
  const kind = element.getAttribute("data-hit-kind");
  return isHitKind(kind) && HIT_KINDS[kind].body;
}

type ReplayType = "pointerdown" | "pointermove" | "pointerup" | "pointercancel";

/** Dispatches a copy of `source` as `type` on `element`, at `at`. */
export function replayPointer(
  type: ReplayType,
  element: Element,
  source: PointerEvent,
  at: HitPoint = pointOf(source),
): void {
  const pressed = type === "pointerdown" || type === "pointermove";
  const event = new PointerEvent(type, {
    bubbles: true,
    cancelable: type !== "pointercancel",
    composed: true,
    pointerId: source.pointerId,
    pointerType: source.pointerType,
    isPrimary: source.isPrimary,
    width: source.width,
    height: source.height,
    pressure: pressed ? Math.max(source.pressure, 0.5) : 0,
    clientX: at.x,
    clientY: at.y,
    screenX: source.screenX + (at.x - source.clientX),
    screenY: source.screenY + (at.y - source.clientY),
    button: type === "pointermove" ? -1 : 0,
    buttons: pressed ? 1 : 0,
    altKey: source.altKey,
    ctrlKey: source.ctrlKey,
    metaKey: source.metaKey,
    shiftKey: source.shiftKey,
  });
  replayed.add(event);
  element.dispatchEvent(event);
}

function replayClick(element: Element, source: PointerEvent, at: HitPoint) {
  const event = new PointerEvent("click", {
    bubbles: true,
    cancelable: true,
    composed: true,
    pointerId: source.pointerId,
    pointerType: source.pointerType,
    isPrimary: source.isPrimary,
    clientX: at.x,
    clientY: at.y,
    detail: 1,
  });
  replayed.add(event);
  element.dispatchEvent(event);
}

/** What the chooser shows; the router owns it and the view renders it. */
export interface ChooserView {
  origin: HitPoint;
  hits: readonly ResolvedHit[];
  /** The opening finger is still down: lifting on a chip picks it. */
  fingerDown: boolean;
  /** The chip under that finger: a hit index, or none. */
  over: number | null;
  /** The chip under the finger is armed: a slide along its axis drags it. */
  armed: boolean;
}

/** A target the router handed a press to, for the inspector to name. */
export interface RoutedTarget {
  kind: HitKind;
  id: string;
}

/** Marks a create menu item so the router can find it under a finger. */
export const CREATE_ITEM_ATTR = "data-create-item";
/** Set on a target while it is armed, for its armed look. */
export const ARMED_ATTR = "data-hit-armed";

/** What the create menu shows; the router owns it and the view renders it. */
export interface CreateView {
  /** Where the long-press landed, viewport px. */
  origin: HitPoint;
  /** The surface under it: a lane, the envelope layer, a pending region. */
  surface: Element;
  /** The opening finger is still down: lifting on an item picks it. */
  fingerDown: boolean;
  /** The item under that finger, by index. */
  over: number | null;
}

/** An armed target, for the timeline to name and announce. */
export interface ArmedTarget extends RoutedTarget {
  axis: DragAxis;
}

/** A soft boundary holding an armed drag, at viewport x. */
export interface DetentView {
  x: number;
  boundary: SoftBoundary;
}

export interface HitRoutingOptions {
  /** A settled touch tap where holding would have opened the chooser. */
  onAmbiguousTap?: (element: Element, origin: HitPoint) => void;
  onPreHold?: (origin: HitPoint | null) => void;
  onChooser?: (view: ChooserView | null) => void;
  onCreate?: (view: CreateView | null) => void;
  /** A target was armed (`null`: the armed drag ended or was cancelled). */
  onArm?: (armed: ArmedTarget | null) => void;
  /**
   * The soft boundaries, in timeline seconds, an armed `target` (at `sec`)
   * detents at; none when absent.
   */
  detents?: (target: RoutedTarget, sec: number) => readonly SoftBoundary[];
  /** The timeline's zoom, to place those boundaries. */
  pxPerSec?: () => number;
  /** An armed drag reached a soft boundary (`null`: it left it, or ended). */
  onDetent?: (detent: DetentView | null) => void;
  /**
   * A press went to a target (`null`: to a surface such as a clip body): a
   * tap, a chip pick, an arm, or a press on a target that takes it at once.
   */
  onTarget?: (target: RoutedTarget | null) => void;
  /**
   * Called as the first pointer lands, before any target sees it; the
   * returned function puts back what that press changed (the selection) when
   * a second finger turns the gesture into a pinch or pan.
   */
  snapshot?: () => () => void;
  /**
   * Auto precision on the phone shell (#1184): `arm` may take an armed target's
   * drag; the arming finger's moves and lift go to it until commit or cancel.
   */
  precision?: PrecisionHandoff;
}

export interface PrecisionHandoff {
  arm: (element: Element, down: PointerEvent) => boolean;
  move: (event: PointerEvent) => void;
  up: (event: PointerEvent) => void;
  cancel: () => void;
}

export interface HitRouter {
  dispose: () => void;
  /** True when the press layer owns `down`, a touch the router deferred. */
  defers: (down: PointerEvent) => boolean;
  claimsClick: (event: Event) => boolean;
  /**
   * The press layer saw a long press: open the chooser, arm or select the
   * one target, or open the create menu.
   */
  longPress: () => void;
  /** Cancels the routed touch when its press is interrupted. */
  cancelPress: (down: PointerEvent) => void;
  /**
   * Commits chip `index`: a tap replay for a pointer pick, or the target's
   * own activation for a keyboard or assistive-technology pick (`null`).
   */
  choose: (index: number, pointerType: string | null) => void;
  /**
   * Opens the create menu at `origin` on `surface` with no finger down: the
   * right-click and keyboard twin of a long press on empty space (#1793).
   */
  openCreate: (origin: HitPoint, surface: Element) => boolean;
  /** Closes the chooser or the create menu with no change. */
  close: () => void;
  /** Drops the armed drag on `element`, whose owner already cancelled it. */
  disarm: (element: Element) => void;
}

type Phase =
  | { kind: "idle" }
  | {
      kind: "routed";
      pointerId: number;
      element: Element;
      origin: HitPoint;
      moved: boolean;
      touch: boolean;
    }
  | {
      kind: "pressing";
      down: PointerEvent;
      origin: HitPoint;
      at: HitPoint;
      hits: ResolvedHit[];
      stopPreHold: (() => void) | null;
      winner: Element;
      /** Where a tap goes: the winner, or a mark a finger's tap reaches. */
      tap: Element;
    }
  | {
      kind: "open";
      view: ChooserView;
      pointerId: number;
      /** The finger that is down, if any, against the chips. */
      finger: ChipFinger;
      /** The settle timer for `finger`. */
      timers: ReturnType<typeof setTimeout>[];
    }
  | {
      kind: "create";
      view: CreateView;
      pointerId: number;
    }
  | {
      /** An armed target: the finger drives it along its axes. */
      kind: "grabbed";
      pointerId: number;
      element: Element;
      offset: HitPoint;
      origin: HitPoint;
      moved: boolean;
      axis: DragAxis;
      /** Where the target was armed; an `x` drag keeps this y. */
      from: HitPoint;
      /** Where it last went. */
      at: HitPoint;
      detents: DetentTrack | null;
    }
  | {
      kind: "precision";
      pointerId: number;
    };

const IDLE: Phase = { kind: "idle" };

/** Every finger (touch pointer) down on the timeline, and whether two or more met there. */
interface MultiTouch {
  /** By pointer id, the press each began with. */
  pointers: Map<number, PointerEvent>;
  /** A second finger landed: pinch or pan owns them all until all lift. */
  multi: boolean;
  /** Puts back what the first press changed (`HitRoutingOptions.snapshot`). */
  restore: (() => void) | null;
}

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
  let suppressClickUntil = 0;
  let ghostScope: GhostPickerScope = "normal";
  const openGhostWindow = (scope: GhostPickerScope = "normal") => {
    suppressClickUntil = Date.now() + GHOST_CLICK_MS;
    ghostScope = scope;
  };
  let redirectedUntil = 0;
  let redirect: {
    tap: Element;
    source: PointerEvent;
    at: HitPoint;
    timer: ReturnType<typeof setTimeout>;
  } | null = null;
  const pendingClicks = new Map<ReturnType<typeof setTimeout>, number>();
  const cancelClicks = (pointerId?: number) => {
    if (
      redirect &&
      (pointerId == null || redirect.source.pointerId === pointerId)
    ) {
      redirect = null;
    }
    for (const [timer, owner] of pendingClicks) {
      if (pointerId != null && pointerId !== owner) continue;
      clearTimeout(timer);
      pendingClicks.delete(timer);
    }
  };
  const deferClick = (element: Element, source: PointerEvent, at: HitPoint) => {
    const timer = setTimeout(() => {
      pendingClicks.delete(timer);
      replayClick(element, source, at);
    }, 0);
    pendingClicks.set(timer, source.pointerId);
  };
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
  const targetOf = (element: Element | null): RoutedTarget | null => {
    const kind = element?.getAttribute("data-hit-kind");
    return element && isHitKind(kind)
      ? { kind, id: element.getAttribute("data-hit-id") ?? "" }
      : null;
  };
  const report = (element: Element | null) =>
    options.onTarget?.(targetOf(element));
  const stop = (event: Event) => {
    event.stopPropagation();
    if (event.cancelable) event.preventDefault();
  };
  /** The browser's own click would land on what the press first hit. */
  const replaceClick = (
    element: Element,
    source: PointerEvent,
    at: HitPoint,
    tap: boolean,
  ) => {
    openGhostWindow();
    if (tap) deferClick(element, source, at);
  };
  const tapOn = (
    element: Element,
    down: PointerEvent,
    up: PointerEvent,
    at: HitPoint,
  ) => {
    replayPointer("pointerdown", element, down, at);
    replayPointer("pointerup", element, up, at);
    replaceClick(element, up, at, true);
  };
  /**
   * The create item the finger is on, once it has moved past the slop from
   * where it pressed: an item under the finger as the menu opens is not a
   * choice, so lifting without moving picks nothing.
   */
  const createItemAt = (at: HitPoint, origin: HitPoint): Element | null =>
    travel(at, origin) < TOUCH_SLOP_PX
      ? null
      : (doc.elementFromPoint?.(at.x, at.y)?.closest(`[${CREATE_ITEM_ATTR}]`) ??
        null);
  /**
   * Where an armed target goes for a finger at `at`: along its own axes
   * only, and held at a soft boundary until pushed past it.
   */
  const drive = (
    armed: Extract<Phase, { kind: "grabbed" }>,
    at: HitPoint,
  ): HitPoint => {
    const wantX = at.x + armed.offset.x;
    const y = armed.axis === "x" ? armed.from.y : at.y + armed.offset.y;
    if (!armed.detents) return { x: wantX, y };
    const step = detentMove(armed.detents, wantX);
    if (step.caught) {
      options.onDetent?.({
        x: boundaryX(armed.detents, step.caught),
        boundary: step.caught,
      });
    } else if (step.released) {
      options.onDetent?.(null);
    }
    return { x: step.x, y };
  };
  /**
   * Arms `element`: presses it at `target`; the finger, which pressed at
   * `finger`, drives it from `offset` away along the target's own axes. A
   * finger already at `at` moves it there.
   */
  const grab = (
    element: Element,
    source: PointerEvent,
    target: HitPoint,
    finger: HitPoint,
    at: HitPoint = finger,
    { usePrecision = true } = {},
  ) => {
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
    const armed: Extract<Phase, { kind: "grabbed" }> = {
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
    element.setAttribute(ARMED_ATTR, "");
    if (routed) options.onArm?.({ ...routed, axis: armed.axis });
    report(element);
    replayPointer("pointerdown", element, source, target);
    if (moved) {
      armed.at = drive(armed, at);
      replayPointer("pointermove", element, source, armed.at);
    }
  };
  /**
   * Chip `index`'s target, measured from where the finger settled: armed if
   * it drags, else selected, as a long-press on it would.
   */
  const grabChip = (
    index: number,
    source: PointerEvent,
    anchor: HitPoint,
    at: HitPoint,
  ) => {
    if (phase.kind !== "open") return;
    const hit = phase.view.hits[index];
    if (!hit) return;
    const { candidate, element } = hit;
    if (selectsOnLongPress(element, candidate.kind)) {
      router.choose(index, source.pointerType);
      return;
    }
    // A chooser chip grab uses the touch grammar (ripple readout, cut-speech
    // dialog, xy envelope drag), not Auto precision (#1184).
    grab(element, source, candidate, anchor, at, { usePrecision: false });
  };
  /** The open chooser's finger is now `finger`; a new anchor restarts its timer. */
  const setFinger = (finger: ChipFinger) => {
    if (phase.kind !== "open") return;
    const open = phase;
    const prev = open.finger;
    open.finger = finger;
    const anchor = finger.kind === "over" ? finger.anchor : null;
    if (anchor === (prev.kind === "over" ? prev.anchor : null)) return;
    for (const timer of open.timers) clearTimeout(timer);
    open.timers = [];
    if (finger.kind !== "over") return;
    const current = () =>
      phase === open &&
      open.finger.kind === "over" &&
      open.finger.anchor === anchor
        ? open.finger
        : null;
    if (!finger.pressed) {
      open.timers.push(
        setTimeout(() => {
          if (!current()) return;
          open.view = { ...open.view, armed: true };
          emit(open.view);
        }, CHIP_SETTLE_MS),
      );
    }
  };

  const onDown = (event: PointerEvent) => {
    if (isReplayed(event)) return;
    lastDown = event;
    if (
      phase.kind === "open" &&
      !phase.view.fingerDown &&
      event.pointerType !== "mouse"
    ) {
      // A finger pressing a chip left open: lift to pick, slide along the
      // target's axis to drag it. Mouse, keys and AT pick through the chip.
      const at = pointOf(event);
      const over = chooserItemAt(doc, at);
      if (over === null) return;
      stop(event);
      phase.pointerId = event.pointerId;
      setFinger(pressChip(over, at, Date.now()));
      phase.view = { ...phase.view, fingerDown: true, over, armed: true };
      emit(phase.view);
      return;
    }
    if (phase.kind !== "idle" || !(event.target instanceof Element)) {
      return;
    }
    // Only the primary button routes: a right press is the context menu's, and
    // replaying it as a left press would start a drag (#1793).
    if (event.pointerType === "mouse" && event.button !== 0) return;
    if (!root.contains(event.target)) return;
    const hit = closestHitTarget(event.target);
    if (!hit && !closestHitSurface(event.target)) return;
    const origin = pointOf(event);
    const hits = resolveHits(root, origin, event.pointerType, hit);
    const directKind = targetOf(hit)?.kind;
    // A target with no box yet is ranked nowhere, so the press stays its own.
    const winner =
      hit && !isBody(hit) && !(directKind && needsDirectHit(directKind))
        ? (hits[0]?.element ?? hit)
        : (hit ?? event.target);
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
        winner,
        tap:
          !hit && !ownsTap(event.target)
            ? (surfaceTapTarget(root, origin) ?? winner)
            : winner,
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

  /**
   * The create menu's pointer and keyboard twin (#1793): a right click, the Menu
   * key or Shift+F10 on a target or lane opens it where a long press on empty
   * space does on touch. A touch long press raises this event too; the press
   * layer already owns that one.
   */
  const onContextMenu = (event: MouseEvent) => {
    const { target } = event;
    if ((event as PointerEvent).pointerType === "touch") return;
    if (!(target instanceof Element)) return;
    // A key press carries no pointer position.
    const keyed = event.clientX === 0 && event.clientY === 0;
    // The key route opens the menu on keydown; the native menu that key press
    // would raise next must not cover it, wherever focus sits.
    if (phase.kind === "create" && keyed) {
      event.preventDefault();
      return;
    }
    if (!root.contains(target)) return;
    // A right click on the timeline while a menu is open moves the menu.
    if (phase.kind !== "idle" && phase.kind !== "create") return;
    if (!closestHitTarget(target) && !closestHitSurface(target)) return;
    event.preventDefault();
    // A key press has no pointer position: use the focused target's.
    const box = keyed ? target.getBoundingClientRect() : null;
    router.openCreate(
      box
        ? { x: box.left + box.width / 2, y: box.top + box.height / 2 }
        : { x: event.clientX, y: event.clientY },
      target,
    );
  };

  const onMove = (event: PointerEvent) => {
    if (isReplayed(event)) return;
    const at = pointOf(event);
    switch (phase.kind) {
      case "pressing": {
        if (event.pointerId === phase.down.pointerId) {
          phase.at = at;
          if (travel(at, phase.origin) > TOUCH_SLOP_PX) phase.stopPreHold?.();
        }
        return;
      }
      case "open": {
        if (event.pointerId !== phase.pointerId || !phase.view.fingerDown)
          return;
        stop(event);
        const over = chooserItemAt(doc, at);
        const overHit = over === null ? undefined : phase.view.hits[over];
        const axis = overHit ? HIT_KINDS[overHit.candidate.kind].axis : "none";
        const now = Date.now();
        const step = moveOnChips(phase.finger, over, axis, at, now);
        if (step.grab && step.finger.kind === "over" && step.finger.rest) {
          // Measured from where the finger rested, so the slop's travel
          // moves the target too.
          grabChip(step.finger.index, event, step.finger.rest, at);
          return;
        }
        setFinger(step.finger);
        const armed = over !== null && isArmed(step.finger, now);
        if (over !== phase.view.over || armed !== phase.view.armed) {
          phase.view = { ...phase.view, over, armed };
          emit(phase.view);
        }
        return;
      }
      case "create": {
        if (event.pointerId !== phase.pointerId || !phase.view.fingerDown)
          return;
        stop(event);
        const item = createItemAt(at, phase.view.origin);
        const over = item ? Number(item.getAttribute(CREATE_ITEM_ATTR)) : null;
        if (over !== phase.view.over) {
          phase.view = { ...phase.view, over };
          emitCreate(phase.view);
        }
        return;
      }
      case "grabbed": {
        if (event.pointerId !== phase.pointerId) return;
        stop(event);
        if (travel(at, phase.origin) >= HANDLE_DRAG_MIN_PX) phase.moved = true;
        phase.at = drive(phase, at);
        replayPointer("pointermove", phase.element, event, phase.at);
        return;
      }
      case "precision": {
        if (event.pointerId !== phase.pointerId) return;
        stop(event);
        options.precision?.move(event);
        return;
      }
      case "routed": {
        if (
          event.pointerId === phase.pointerId &&
          travel(at, phase.origin) >= HANDLE_DRAG_MIN_PX
        ) {
          phase.moved = true;
        }
        return;
      }
      default:
    }
  };

  const onUp = (event: PointerEvent) => {
    if (isReplayed(event)) return;
    const at = pointOf(event);
    switch (phase.kind) {
      case "pressing": {
        if (event.pointerId !== phase.down.pointerId) return;
        // A tap, replayed while the pointer is live. The press layer stops
        // the browser's own click, so no target sees two.
        phase.at = at;
        const press = settle();
        if (!press) return;
        const { tap, winner, down, origin } = press;
        report(tap);
        // Reserve the cue before replaying the tap, which may raise another
        // first-use tip (for example, Trim). The ordinary tap remains intact.
        if (press.hits.length >= 2) options.onAmbiguousTap?.(tap, origin);
        if (tap !== winner) {
          const timer = setTimeout(() => {
            pendingClicks.delete(timer);
            redirect = null;
            replayClick(tap, event, origin);
          }, GHOST_CLICK_MS);
          pendingClicks.set(timer, event.pointerId);
          redirect = { tap, source: event, at: origin, timer };
          redirectedUntil = Date.now() + GHOST_CLICK_MS;
          return;
        }
        replayPointer("pointerdown", tap, down, origin);
        replayPointer("pointerup", tap, event, origin);
        deferClick(tap, event, origin);
        return;
      }
      case "open": {
        if (!phase.view.fingerDown) {
          const release = releasedChooser(doc, lastDown, event);
          if (release.kind === "navigation") {
            stop(event);
            openGhostWindow("navigation");
            if (release.control) replayClick(release.control, event, at);
          } else if (release.kind === "target")
            router.choose(release.index, event.pointerType);
          return;
        }
        if (event.pointerId !== phase.pointerId) return;
        stop(event);
        setFinger(AWAY);
        const over = chooserItemAt(doc, at);
        if (over !== null) {
          router.choose(over, event.pointerType);
          return;
        }
        // Lifting anywhere but a chip leaves the chips open to tap.
        openGhostWindow();
        phase.view = {
          ...phase.view,
          fingerDown: false,
          over: null,
          armed: false,
        };
        emit(phase.view);
        return;
      }
      case "create": {
        if (!phase.view.fingerDown || event.pointerId !== phase.pointerId)
          return;
        stop(event);
        openGhostWindow();
        const item = createItemAt(at, phase.view.origin);
        if (item) {
          // Picked by lifting on it: the item's own click runs its command.
          setPhase(IDLE);
          replayClick(item, event, at);
          return;
        }
        // Lifting anywhere but an item leaves the menu open to tap. The Sheet
        // can sit under the finger, so the lift's own compat click may land on
        // an item; it is not a choice.
        ghostScope = "create";
        phase.view = { ...phase.view, fingerDown: false, over: null };
        emitCreate(phase.view);
        return;
      }
      case "grabbed": {
        if (event.pointerId !== phase.pointerId) return;
        const armed = phase;
        stop(event);
        const to = drive(armed, at);
        setPhase(IDLE);
        replayPointer("pointerup", armed.element, event, to);
        // A hold released where it started is a slow tap.
        replaceClick(armed.element, event, to, !armed.moved);
        return;
      }
      case "precision": {
        if (event.pointerId !== phase.pointerId) return;
        stop(event);
        openGhostWindow();
        phase = IDLE;
        options.precision?.up(event);
        return;
      }
      case "routed": {
        if (event.pointerId !== phase.pointerId) return;
        const { element, moved } = phase;
        setPhase(IDLE);
        replaceClick(element, event, at, !moved);
        return;
      }
      default:
    }
  };

  const onCancel = (event: PointerEvent) => {
    // Cancels without a pointer type are not the browser's.
    if (isReplayed(event) || !event.pointerType) return;
    cancelClicks(event.pointerId);
    if (phase.kind === "grabbed" && phase.pointerId === event.pointerId) {
      const { element } = phase;
      setPhase(IDLE);
      replayPointer("pointercancel", element, event);
      return;
    }
    const pointerId =
      phase.kind === "pressing"
        ? phase.down.pointerId
        : phase.kind === "idle"
          ? null
          : phase.pointerId;
    if (pointerId === event.pointerId) setPhase(IDLE);
  };

  const onClick = (event: MouseEvent) => {
    if (redirect && !isReplayed(event)) {
      const { tap, source, at, timer } = redirect;
      redirect = null;
      clearTimeout(timer);
      pendingClicks.delete(timer);
      if (!(event.target instanceof Node && tap.contains(event.target))) {
        replayClick(tap, source, at);
      }
    }
    if (isReplayed(event)) return;
    if (Date.now() >= suppressClickUntil) {
      ghostScope = "normal";
      return;
    }
    if (allowsGhostPickerClick(event, ghostScope, CREATE_ITEM_ATTR)) return;
    suppressClickUntil = 0;
    ghostScope = "normal";
    event.stopPropagation();
    event.preventDefault();
  };

  /**
   * A second finger landed while one was down: every pointer's uncommitted
   * action is cancelled and rolled back, and the pinch or pan (touch events,
   * `timelineZoomGestures.ts`) owns them all until the last one lifts.
   */
  const yieldToMultiTouch = () => {
    cancelClicks();
    const owned = phase;
    setPhase(IDLE);
    gesture.multi = true;
    // No click belongs to a pinch: a finger lifting before the other is not
    // a tap. The window closes once the last finger lifts.
    suppressClickUntil = Number.POSITIVE_INFINITY;
    ghostScope = "normal";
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
  };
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
        suppressClickUntil = 0;
        ghostScope = "normal";
        redirectedUntil = 0;
        if (redirect) {
          clearTimeout(redirect.timer);
          pendingClicks.delete(redirect.timer);
          redirect = null;
        }
      }
      if (
        type === "down" &&
        event.pointerType === "touch" &&
        event.target instanceof Node &&
        ownsTouch(event.target)
      ) {
        if (pointers.size === 0) gesture.restore = options.snapshot?.() ?? null;
        else if (!gesture.multi) yieldToMultiTouch();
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
        yieldToMultiTouch();
      }
      if (gesture.multi && pointers.has(event.pointerId)) {
        event.stopImmediatePropagation();
        if (event.cancelable) event.preventDefault();
        if (type === "up" || type === "cancel") {
          pointers.delete(event.pointerId);
          if (pointers.size === 0) {
            gesture.multi = false;
            openGhostWindow();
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
    ["contextmenu", onContextMenu],
  ] as const;
  for (const [type, listener] of listeners) {
    doc.addEventListener(type, listener as EventListener, true);
  }

  /** The deferred press, if the finger stayed within the slop. */
  const settle = () => {
    if (phase.kind !== "pressing") return null;
    const press = phase;
    setPhase(IDLE);
    return travel(press.at, press.origin) <= TOUCH_SLOP_PX ? press : null;
  };

  const router: HitRouter = {
    dispose() {
      cancelClicks();
      setPhase(IDLE);
      root.removeEventListener("touchmove", onTouchMove as EventListener);
      for (const [type, listener] of listeners) {
        doc.removeEventListener(type, listener as EventListener, true);
      }
    },
    claimsClick(event) {
      if (isReplayed(event) || Date.now() >= redirectedUntil) return false;
      redirectedUntil = 0;
      return true;
    },
    defers(down) {
      return phase.kind === "pressing" && phase.down === down;
    },
    cancelPress(down) {
      if (gesture.pointers.get(down.pointerId) === down) cancel(down);
    },
    longPress() {
      const press = settle();
      if (!press) return;
      const { down, origin, hits, winner } = press;
      if (hits.length === 0) {
        // Empty space: what can be made here.
        phase = {
          kind: "create",
          pointerId: down.pointerId,
          view: { origin, surface: winner, fingerDown: true, over: null },
        };
        emitCreate(phase.view);
        return;
      }
      if (hits.length === 1) {
        const [hit] = hits;
        if (!hit) return;
        if (selectsOnLongPress(hit.element, hit.candidate.kind)) {
          report(hit.element);
          tapOn(hit.element, down, down, hit.candidate);
        } else {
          grab(hit.element, down, hit.candidate, origin);
        }
        return;
      }
      phase = {
        kind: "open",
        pointerId: down.pointerId,
        finger: AWAY,
        timers: [],
        view: {
          origin,
          hits,
          fingerDown: true,
          over: null,
          armed: false,
        },
      };
      emit(phase.view);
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
      if (pointer && lastDown) {
        tapOn(element, lastDown, lastDown, at);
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
    },
    openCreate(origin, surface) {
      if (phase.kind !== "idle" && phase.kind !== "create") return false;
      setPhase({
        kind: "create",
        pointerId: -1,
        view: { origin, surface, fingerDown: false, over: null },
      });
      emitCreate((phase as Extract<Phase, { kind: "create" }>).view);
      return true;
    },
    close() {
      if (phase.kind !== "open" && phase.kind !== "create") return;
      setPhase(IDLE);
      // A tap outside closes on its press; its click must not reach whatever
      // the chooser or menu was covering.
      openGhostWindow();
    },
    disarm(element) {
      if (phase.kind === "grabbed" && phase.element === element) setPhase(IDLE);
    },
  };
  return router;
}

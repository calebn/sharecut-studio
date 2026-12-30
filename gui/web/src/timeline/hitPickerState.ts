import { CHIP_SETTLE_MS, TOUCH_SLOP_PX } from "../hooks/gestureConstants";
import {
  AWAY,
  type ChipFinger,
  chooserItemAt,
  isArmed,
  moveOnChips,
  pressChip,
  releasedChooser,
} from "./chipGesture";
import { type HitPoint, pointOf, travel } from "./hitCandidates";
import type { HitClickGate } from "./hitClickGate";
import { selectsOnLongPress } from "./hitGrabActions";
import { replayClick } from "./hitReplay";
import type {
  ChooserView,
  CreatePhase,
  CreateView,
  OpenPhase,
  Phase,
  PressingPhase,
} from "./hitRoutingTypes";
import { HIT_KINDS } from "./inputContract";

export interface PickerContext {
  doc: Document;
  createItemAttr: string;
  clickGate: HitClickGate;
  getPhase: () => Phase;
  setPhase: (next: Phase) => void;
  emitChooser: (view: ChooserView | null) => void;
  emitCreate: (view: CreateView | null) => void;
  stop: (event: Event) => void;
  choose: (index: number, pointerType: string | null) => void;
  grabChip: (
    index: number,
    source: PointerEvent,
    anchor: HitPoint,
    at: HitPoint,
  ) => void;
}

/**
 * The create item the finger is on, once it has moved past the slop from
 * where it pressed: an item under the finger as the menu opens is not a
 * choice, so lifting without moving picks nothing.
 */
function createItemAt(
  doc: Document,
  at: HitPoint,
  origin: HitPoint,
  createItemAttr: string,
): Element | null {
  return travel(at, origin) < TOUCH_SLOP_PX
    ? null
    : (doc.elementFromPoint?.(at.x, at.y)?.closest(`[${createItemAttr}]`) ??
        null);
}

/** The open chooser's finger is now `finger`; a new anchor restarts its timer. */
export function setChooserFinger(ctx: PickerContext, finger: ChipFinger): void {
  const phase = ctx.getPhase();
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
    ctx.getPhase() === open &&
    open.finger.kind === "over" &&
    open.finger.anchor === anchor
      ? open.finger
      : null;
  if (!finger.pressed) {
    open.timers.push(
      setTimeout(() => {
        if (!current()) return;
        open.view = { ...open.view, armed: true };
        ctx.emitChooser(open.view);
      }, CHIP_SETTLE_MS),
    );
  }
}

/** Handles a pointer press on an already-open chooser chip. */
export function pressOpenChooser(
  ctx: PickerContext,
  phase: OpenPhase,
  event: PointerEvent,
): boolean {
  // A finger pressing a chip left open: lift to pick, slide along the
  // target's axis to drag it. Mouse, keys and AT pick through the chip.
  const at = pointOf(event);
  const over = chooserItemAt(ctx.doc, at);
  if (over === null) return false;
  ctx.stop(event);
  phase.pointerId = event.pointerId;
  setChooserFinger(ctx, pressChip(over, at, Date.now()));
  phase.view = { ...phase.view, fingerDown: true, over, armed: true };
  ctx.emitChooser(phase.view);
  return true;
}

/** Handles pointer movement while the target chooser is open. */
export function moveOpenChooser(
  ctx: PickerContext,
  phase: OpenPhase,
  event: PointerEvent,
  at: HitPoint,
): void {
  if (event.pointerId !== phase.pointerId || !phase.view.fingerDown) return;
  ctx.stop(event);
  const over = chooserItemAt(ctx.doc, at);
  const overHit = over === null ? undefined : phase.view.hits[over];
  const axis = overHit ? HIT_KINDS[overHit.candidate.kind].axis : "none";
  const now = Date.now();
  const step = moveOnChips(phase.finger, over, axis, at, now);
  if (step.grab && step.finger.kind === "over" && step.finger.rest) {
    // Measured from where the finger rested, so the slop's travel
    // moves the target too.
    ctx.grabChip(step.finger.index, event, step.finger.rest, at);
    return;
  }
  setChooserFinger(ctx, step.finger);
  const armed = over !== null && isArmed(step.finger, now);
  if (over !== phase.view.over || armed !== phase.view.armed) {
    phase.view = { ...phase.view, over, armed };
    ctx.emitChooser(phase.view);
  }
}

/** Handles pointer release while the target chooser is open. */
export function releaseOpenChooser(
  ctx: PickerContext,
  phase: OpenPhase,
  event: PointerEvent,
  at: HitPoint,
  lastDown: PointerEvent | null,
): void {
  if (!phase.view.fingerDown) {
    const release = releasedChooser(ctx.doc, lastDown, event);
    if (release.kind === "navigation") {
      ctx.stop(event);
      ctx.clickGate.openGhostWindow("navigation");
      if (release.control) replayClick(release.control, event, at);
    } else if (release.kind === "target") {
      ctx.choose(release.index, event.pointerType);
    }
    return;
  }
  if (event.pointerId !== phase.pointerId) return;
  ctx.stop(event);
  setChooserFinger(ctx, AWAY);
  const over = chooserItemAt(ctx.doc, at);
  if (over !== null) {
    ctx.choose(over, event.pointerType);
    return;
  }
  // Lifting anywhere but a chip leaves the chips open to tap.
  ctx.clickGate.openGhostWindow();
  phase.view = {
    ...phase.view,
    fingerDown: false,
    over: null,
    armed: false,
  };
  ctx.emitChooser(phase.view);
}

/** Handles pointer movement while the create menu is open. */
export function moveCreateMenu(
  ctx: PickerContext,
  phase: CreatePhase,
  event: PointerEvent,
  at: HitPoint,
): void {
  if (event.pointerId !== phase.pointerId || !phase.view.fingerDown) return;
  ctx.stop(event);
  const item = createItemAt(ctx.doc, at, phase.view.origin, ctx.createItemAttr);
  const over = item ? Number(item.getAttribute(ctx.createItemAttr)) : null;
  if (over !== phase.view.over) {
    phase.view = { ...phase.view, over };
    ctx.emitCreate(phase.view);
  }
}

/** Handles pointer release while the create menu is open. */
export function releaseCreateMenu(
  ctx: PickerContext,
  phase: CreatePhase,
  event: PointerEvent,
  at: HitPoint,
): void {
  if (!phase.view.fingerDown || event.pointerId !== phase.pointerId) return;
  ctx.stop(event);
  ctx.clickGate.openGhostWindow();
  const item = createItemAt(ctx.doc, at, phase.view.origin, ctx.createItemAttr);
  if (item) {
    // Picked by lifting on it: the item's own click runs its command.
    ctx.setPhase({ kind: "idle" });
    replayClick(item, event, at);
    return;
  }
  // Lifting anywhere but an item leaves the menu open to tap. The Sheet
  // can sit under the finger, so the lift's own compat click may land on
  // an item; it is not a choice.
  ctx.clickGate.setGhostScope("create");
  phase.view = { ...phase.view, fingerDown: false, over: null };
  ctx.emitCreate(phase.view);
}

/**
 * Chip `index`'s target, measured from where the finger settled: armed if
 * it drags, else selected, as a long-press on it would.
 */
export function grabChooserChip(
  ctx: PickerContext,
  index: number,
  source: PointerEvent,
  anchor: HitPoint,
  at: HitPoint,
  grab: (
    element: Element,
    source: PointerEvent,
    target: HitPoint,
    finger: HitPoint,
    at?: HitPoint,
    opts?: { usePrecision?: boolean; quiet?: boolean },
  ) => void,
): void {
  const phase = ctx.getPhase();
  if (phase.kind !== "open") return;
  const hit = phase.view.hits[index];
  if (!hit) return;
  const { candidate, element } = hit;
  if (selectsOnLongPress(element, candidate.kind)) {
    ctx.choose(index, source.pointerType);
    return;
  }
  // A chooser chip grab uses the touch grammar (ripple readout, cut-speech
  // dialog, xy envelope drag), not Auto precision (#1184).
  grab(element, source, candidate, anchor, at, { usePrecision: false });
}

/** Handles a settled long-press: opens create menu, grabs/selects one target, or opens chooser. */
export function applyLongPress(
  ctx: PickerContext,
  press: PressingPhase,
  report: (element: Element | null) => void,
  grab: (
    element: Element,
    source: PointerEvent,
    target: HitPoint,
    finger: HitPoint,
  ) => void,
): void {
  const { down, origin, hits, winner } = press;
  if (hits.length === 0) {
    // Empty space: what can be made here.
    const view: CreateView = {
      origin,
      surface: winner,
      fingerDown: true,
      over: null,
    };
    ctx.setPhase({
      kind: "create",
      pointerId: down.pointerId,
      view,
    });
    ctx.emitCreate(view);
    return;
  }
  if (hits.length === 1) {
    const [hit] = hits;
    if (!hit) return;
    if (selectsOnLongPress(hit.element, hit.candidate.kind)) {
      report(hit.element);
      ctx.clickGate.tapOn(hit.element, down, down, hit.candidate);
    } else {
      grab(hit.element, down, hit.candidate, origin);
    }
    return;
  }
  const view: ChooserView = {
    origin,
    hits,
    fingerDown: true,
    over: null,
    armed: false,
  };
  ctx.setPhase({
    kind: "open",
    pointerId: down.pointerId,
    finger: AWAY,
    timers: [],
    view,
  });
  ctx.emitChooser(view);
}

/** Opens the create menu with no finger down (context menu / keyboard twin). */
export function openCreateMenu(
  ctx: PickerContext,
  origin: HitPoint,
  surface: Element,
): boolean {
  const phase = ctx.getPhase();
  if (phase.kind !== "idle" && phase.kind !== "create") return false;
  const view: CreateView = {
    origin,
    surface,
    fingerDown: false,
    over: null,
  };
  ctx.setPhase({
    kind: "create",
    pointerId: -1,
    view,
  });
  ctx.emitCreate(view);
  return true;
}

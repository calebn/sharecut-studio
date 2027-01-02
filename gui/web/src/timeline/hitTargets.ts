/**
 * DOM side of the hit resolver: timeline targets mark themselves with
 * `hitTargetProps`, plain hit areas behind them with `HIT_SURFACE_PROPS`, and
 * `resolveHits` turns the marked elements near a pointer into ranked
 * candidates paired with their elements.
 */
import {
  type HitCandidate,
  type HitPoint,
  type HitTarget,
  hitRadiusPx,
  rankHitTargets,
} from "./hitCandidates";
import {
  HIT_KIND_NAMES,
  type HitKind,
  isHitKind,
  surfaceTapReach,
} from "./inputContract";

const KIND_ATTR = "data-hit-kind";
const SURFACE_ATTR = "data-hit-surface";
const OWN_TAP_ATTR = "data-hit-own-tap";
export const FIXED_ATTR = "data-hit-fixed";

const SURFACE_TAP_SELECTOR = HIT_KIND_NAMES.filter(
  (kind) => surfaceTapReach(kind) !== undefined,
)
  .map((kind) => `[${KIND_ATTR}="${kind}"]`)
  .join(", ");

export type HitTargetAttrs = {
  "data-hit-kind": HitKind;
  "data-hit-id": string;
  "data-hit-selected"?: "true";
  /** Timeline seconds, for the chooser's label. */
  "data-hit-time": string;
  /** Envelope gain, or the Seam id / pending edit type. */
  "data-hit-detail"?: string;
  /** A body's length in seconds from `data-hit-time`, its start. */
  "data-hit-span"?: string;
  /** A target that selects but never arms: its drag is not open to this person. */
  "data-hit-fixed"?: "true";
};

export function hitTargetProps(
  kind: HitKind,
  id: string,
  timeSec: number,
  opts: {
    selected?: boolean;
    detail?: string;
    spanSec?: number;
    fixed?: boolean;
  } = {},
): HitTargetAttrs {
  const attrs: HitTargetAttrs = {
    "data-hit-kind": kind,
    "data-hit-id": id,
    "data-hit-time": String(timeSec),
  };
  if (opts.selected) attrs["data-hit-selected"] = "true";
  if (opts.detail != null) attrs["data-hit-detail"] = opts.detail;
  if (opts.spanSec != null) attrs["data-hit-span"] = String(opts.spanSec);
  if (opts.fixed) attrs["data-hit-fixed"] = "true";
  return attrs;
}

/**
 * A hit area behind the targets that only takes taps (a lane, the envelope
 * layer, a wide pending region): a long-press there opens the create menu.
 */
export const HIT_SURFACE_PROPS = { [SURFACE_ATTR]: "" } as const;

/**
 * A surface whose tap is its own (a pending region selects its edit, the
 * envelope strip adds a point), so a finger's tap on it never redirects to a
 * Seam diamond beside it.
 */
export const OWN_TAP_HIT_SURFACE_PROPS = {
  [SURFACE_ATTR]: "",
  [OWN_TAP_ATTR]: "",
} as const;

/** A ranked candidate and the element that owns its gestures. */
export interface ResolvedHit {
  candidate: HitCandidate;
  element: Element;
}

export function closestHitTarget(node: EventTarget | null): Element | null {
  return node instanceof Element ? node.closest(`[${KIND_ATTR}]`) : null;
}

export function closestHitSurface(node: EventTarget | null): Element | null {
  return node instanceof Element ? node.closest(`[${SURFACE_ATTR}]`) : null;
}

export function ownsTap(node: EventTarget | null): boolean {
  return closestHitSurface(node)?.hasAttribute(OWN_TAP_ATTR) ?? false;
}

export function hitTimeSec(element: Element): number {
  return Number(element.getAttribute("data-hit-time"));
}

/** A body's length in seconds; 0 for a target that is a point or an edge. */
export function hitSpanSec(element: Element): number {
  return Number(element.getAttribute("data-hit-span") ?? 0);
}

export function hitDetail(element: Element): string | null {
  return element.getAttribute("data-hit-detail");
}

type DomTarget = HitTarget & { element: Element };

function readTarget(element: Element): DomTarget | null {
  const kind = element.getAttribute(KIND_ATTR);
  if (!isHitKind(kind)) {
    return null;
  }
  const r = element.getBoundingClientRect();
  if (r.width <= 0 && r.height <= 0) {
    return null;
  }
  return {
    element,
    kind,
    id: element.getAttribute("data-hit-id") ?? "",
    rect: { left: r.left, top: r.top, right: r.right, bottom: r.bottom },
    selected:
      element.getAttribute("data-hit-selected") === "true" ||
      (!surfaceTapReach(kind) && element === document.activeElement),
  };
}

/** Painted, hit-testable, and not covered by chrome outside `root`. */
function reachable(root: Element, element: Element, at: HitPoint): boolean {
  const style = getComputedStyle(element);
  if (style.pointerEvents === "none" || style.visibility !== "visible") {
    return false;
  }
  const top = document.elementFromPoint?.(at.x, at.y);
  return top == null || root.contains(top);
}

/** Generous overhang/border margin added to hit reach during spatial pruning. */
const SPATIAL_PAD_PX = 48;

function parseInlinePx(raw: string): number | null {
  const s = raw.trim();
  if (s === "0") return 0;
  if (!s.endsWith("px")) return null;
  const numStr = s.slice(0, -2);
  if (numStr.length === 0 || /\s/.test(numStr)) return null;
  const val = Number(numStr);
  return Number.isFinite(val) ? val : null;
}

function laneInnerXOrigin(el: Element): number | null {
  const box = el.getBoundingClientRect();
  if (
    box.width <= 0 ||
    el.classList.contains("is-settling") ||
    getComputedStyle(el).direction === "rtl"
  ) {
    return null;
  }
  return box.left;
}

function collectTargets(
  node: Element,
  pointer: HitPoint,
  pad: number,
  hit: Element | null,
  laneInnerLeft: number | null,
  out: DomTarget[],
): void {
  for (
    let child = node.firstElementChild;
    child;
    child = child.nextElementSibling
  ) {
    if (child.classList.contains("lane-row") && !(hit && child.contains(hit))) {
      const rowBox = child.getBoundingClientRect();
      if (
        rowBox.height > 0 &&
        (pointer.y < rowBox.top - pad || pointer.y > rowBox.bottom + pad)
      ) {
        continue;
      }
    }
    let nextLaneInnerLeft = laneInnerLeft;
    if (child.classList.contains("lane-inner")) {
      nextLaneInnerLeft = laneInnerXOrigin(child);
    } else if (
      laneInnerLeft !== null &&
      child instanceof HTMLElement &&
      child.classList.contains("clip-block") &&
      !(hit && child.contains(hit))
    ) {
      const leftPx = parseInlinePx(child.style.left);
      const widthPx = parseInlinePx(child.style.width);
      if (leftPx !== null && widthPx !== null) {
        const approxLeft = laneInnerLeft + leftPx;
        const approxRight = approxLeft + widthPx;
        if (pointer.x < approxLeft - pad || pointer.x > approxRight + pad) {
          continue;
        }
      }
    }
    if (child.hasAttribute(KIND_ATTR)) {
      const target = readTarget(child);
      if (target) {
        out.push(target);
      }
    }
    if (child.firstElementChild) {
      collectTargets(child, pointer, pad, hit, nextLaneInnerLeft, out);
    }
  }
}

/**
 * Marked targets under `root` within the pointer's reach, ranked. `hit` is the
 * element the browser hit; its target is always kept. A target that is hidden,
 * click-through, or whose nearest point sits under chrome outside `root`
 * (sticky headers, sheets) is out of reach.
 */
export function resolveHits(
  root: Element,
  pointer: HitPoint,
  pointerType: string,
  hit: Element | null,
): ResolvedHit[] {
  const radius = hitRadiusPx(pointerType);
  const pad = radius + SPATIAL_PAD_PX;
  const rootLaneLeft = root.classList.contains("lane-inner")
    ? laneInnerXOrigin(root)
    : null;
  const targets: DomTarget[] = [];
  collectTargets(root, pointer, pad, hit, rootLaneLeft, targets);
  const hitTarget = hit
    ? (targets.find((t) => t.element === hit) ?? null)
    : null;
  return rankHitTargets(targets, pointer, radius, hitTarget, (target, at) =>
    reachable(root, target.element, at),
  ).map(({ candidate, target }) => ({ candidate, element: target.element }));
}

/**
 * The mark a finger's tap on a plain surface goes to: the nearest target of a
 * kind with a `surfaceTap` reach whose horizontal reach and top-down height
 * hold the point. Nothing above a mark's top, in the lane above, or lower in
 * its lane is taken.
 */
export function surfaceTapTarget(root: Element, at: HitPoint): Element | null {
  if (!SURFACE_TAP_SELECTOR) return null;
  let best: Element | null = null;
  let bestDx = Number.POSITIVE_INFINITY;
  for (const element of root.querySelectorAll(SURFACE_TAP_SELECTOR)) {
    const kind = element.getAttribute(KIND_ATTR);
    const reach = isHitKind(kind) ? surfaceTapReach(kind) : undefined;
    if (!reach) continue;
    const box = element.getBoundingClientRect();
    const dx = Math.max(box.left - at.x, at.x - box.right, 0);
    if (
      dx > reach.reachPx ||
      at.y < box.top ||
      at.y > box.top + reach.heightPx ||
      dx >= bestDx ||
      !reachable(root, element, at)
    ) {
      continue;
    }
    best = element;
    bestDx = dx;
  }
  return best;
}

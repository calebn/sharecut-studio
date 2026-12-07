import { areaRects } from "../ui/anchoredPlacement";

export type Box = { left: number; top: number; right: number; bottom: number };

export type TrimHintInput = {
  clip: Box;
  /** The part of the screen a tip may occupy: the lanes' visible window, margins taken off. */
  view: Box;
  tip: { width: number; height: number };
  /** Width of the start trim handle's strip, at the clip's left edge. */
  handle: number;
  gap: number;
  /** A lower bound for an over-clip fallback clear of fade corners. */
  withinTop?: number;
  obstacles?: readonly Box[];
};

const clamp = (v: number, lo: number, hi: number) =>
  Math.max(lo, Math.min(v, hi));

/**
 * Where the one-time trim tip goes, as its top-left corner in screen px, or
 * null when no spot shows all of it. Tried in order: above the clip, below it,
 * then over the clip itself past the start handle. It starts at the clip's
 * start, pulled back inside the view, and never lies over the handle. Over the
 * clip it rides up to the view's bottom edge when its usual inset would cross it.
 */
export function placeTrimHint(
  input: TrimHintInput,
): { left: number; top: number } | null {
  const { clip, view, tip, handle, gap } = input;
  const free = (left: number, top: number) =>
    !(input.obstacles ?? []).some(
      (o) =>
        left < o.right &&
        left + tip.width > o.left &&
        top < o.bottom &&
        top + tip.height > o.top,
    );
  if (tip.width > view.right - view.left) return null;
  const beside = clamp(clip.left, view.left, view.right - tip.width);
  const above = clip.top - gap - tip.height;
  if (
    above >= view.top &&
    above + tip.height <= view.bottom &&
    free(beside, above)
  )
    return { left: beside, top: above };
  const below = clip.bottom + gap;
  if (
    below >= view.top &&
    below + tip.height <= view.bottom &&
    free(beside, below)
  )
    return { left: beside, top: below };
  // A point-anchored chooser cue can sit a few pixels lower when an
  // overlapping handle straddles the first below spot. Keep it beside
  // the tap, with the whole bubble clear of every obstacle.
  if (clip.left === clip.right && clip.top === clip.bottom) {
    const clearBelow = Math.max(
      below,
      ...(input.obstacles ?? [])
        .filter(
          (o) =>
            o.left < beside + tip.width &&
            o.right > beside &&
            o.top < below &&
            o.bottom > below,
        )
        .map((o) => o.bottom),
    );
    if (
      clearBelow > below &&
      clearBelow >= view.top &&
      clearBelow + tip.height <= view.bottom &&
      free(beside, clearBelow)
    )
      return { left: beside, top: clearBelow };
  }
  const inner = clamp(
    clip.left + handle + gap,
    view.left,
    view.right - tip.width,
  );
  const lowest = Math.max(clip.top, input.withinTop ?? clip.top);
  const within = Math.max(clip.top + gap, input.withinTop ?? clip.top);
  const snug = view.bottom - tip.height;
  for (const top of snug >= lowest && snug < within ? [within, snug] : [within])
    if (
      inner >= clip.left + handle &&
      inner < clip.right &&
      top >= view.top &&
      top < clip.bottom &&
      top + tip.height <= view.bottom &&
      free(inner, top)
    )
      return { left: inner, top };
  return null;
}

function floatingCorner(clip: Element): HTMLElement | null {
  return (
    clip
      .closest(".phone-edit-lanes, .edit-timeline-col")
      ?.querySelector<HTMLElement>(":scope > .edit-corner") ?? null
  );
}

/** The lane-local chrome, selected trim strips and fade corners. Nonzero
 * fades may be visible on unselected clips. Observe inactive corners as well,
 * so a change in their reachability also re-places the tip. */
export function coachObstacleElements(clip: Element): Element[] {
  const corner = floatingCorner(clip);
  const workspace = clip.closest(".edit-workspace");
  const handles = clip
    .closest(".timeline-scroll")
    ?.querySelectorAll(".clip-block.selected .trim-handle, .fade-corner");
  return [
    ...(corner ? [corner] : []),
    ...(workspace?.querySelectorAll(".sys-actions--floating") ?? []),
    ...(handles ?? []),
  ];
}

function isShownObstacle(element: Element): boolean {
  const style = getComputedStyle(element);
  return (
    style.visibility !== "hidden" &&
    (!element.classList.contains("fade-corner") ||
      style.pointerEvents !== "none")
  );
}

export function coachObstacles(clip: Element): Box[] {
  return areaRects(coachObstacleElements(clip).filter(isShownObstacle)).map(
    ({ left, top, right, bottom }) => ({ left, top, right, bottom }),
  );
}

/** On an over-clip fallback the true trim strips and visible fade corners can
 * extend inward past the nominal handle. Re-fit between both edges if possible. */
export function trimInnerView(
  clip: Element,
  view: Box,
  clearFades = true,
): Box | null {
  const start = clip.querySelector(".trim-handle.in")?.getBoundingClientRect();
  const end = clip.querySelector(".trim-handle.out")?.getBoundingClientRect();
  if (!start?.width || !end?.width) return null;
  const fadeIn = clip.querySelector(".fade-corner.in");
  const fadeOut = clip.querySelector(".fade-corner.out");
  const left = Math.max(
    view.left,
    start.right,
    clearFades && fadeIn && isShownObstacle(fadeIn)
      ? fadeIn.getBoundingClientRect().right
      : start.right,
  );
  const right = Math.min(
    view.right,
    end.left,
    clearFades && fadeOut && isShownObstacle(fadeOut)
      ? fadeOut.getBoundingClientRect().left
      : end.left,
  );
  return right > left && (left > view.left || right < view.right)
    ? { ...view, left, right }
    : null;
}

/** The first over-clip y that is below every reachable fade on the clip. */
export function belowFadeCorners(clip: Element): number | null {
  const bottoms = [...clip.querySelectorAll(".fade-corner")]
    .filter(isShownObstacle)
    .map((element) => element.getBoundingClientRect().bottom);
  return bottoms.length ? Math.max(...bottoms) : null;
}

/** The screen area the lanes show: not under the track headers, the sticky ruler or the viewport edge. */
export function visibleLanes(clip: Element, margin: number): Box {
  const view = { left: 0, top: 0, right: innerWidth, bottom: innerHeight };
  const scroller = clip.closest<HTMLElement>(".timeline-scroll");
  if (scroller) {
    const s = scroller.getBoundingClientRect();
    view.left = Math.max(view.left, s.left);
    view.top = Math.max(view.top, s.top);
    view.right = Math.min(view.right, s.left + scroller.clientWidth);
    view.bottom = Math.min(view.bottom, s.top + scroller.clientHeight);
    const headers = scroller.querySelector(".track-headers");
    if (headers)
      view.left = Math.max(view.left, headers.getBoundingClientRect().right);
    for (const row of scroller.querySelectorAll(
      ".timeline-ruler, .marker-lane",
    ))
      view.top = Math.max(view.top, row.getBoundingClientRect().bottom);
  }
  return {
    left: view.left + margin,
    top: view.top + margin,
    right: view.right - margin,
    bottom: view.bottom - margin,
  };
}

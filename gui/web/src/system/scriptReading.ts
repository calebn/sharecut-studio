/**
 * Scroll `el` into view inside `body` along the vertical axis.
 */
export function scrollWithin(
  body: HTMLElement,
  el: HTMLElement,
  block: ScrollLogicalPosition,
) {
  const box = body.getBoundingClientRect();
  const rect = el.getBoundingClientRect();
  const top = rect.top - box.top + body.scrollTop;
  const bottom = top + rect.height;
  const view = body.clientHeight;
  const from = body.scrollTop;
  let to = from;
  if (block === "center") to = top - (view - rect.height) / 2;
  else if (block === "start") to = top;
  else if (block === "end") to = bottom - view;
  else if (top < from) to = top;
  else if (bottom > from + view) to = bottom - view;
  if (to !== from) body.scrollTop = Math.max(0, to);
}

function clipsOverflow(overflow: string) {
  return /^(auto|scroll|hidden|clip|overlay)$/.test(overflow);
}

/**
 * Return `body` and every ancestor that clips overflow so resize/scroll
 * observers can track viewport changes.
 */
export function readingObservationTargets(body: HTMLElement): Element[] {
  const targets: Element[] = [body];
  for (let owner = body.parentElement; owner; owner = owner.parentElement) {
    const style = getComputedStyle(owner);
    if (clipsOverflow(style.overflowX) || clipsOverflow(style.overflowY))
      targets.push(owner);
  }
  return targets;
}

/**
 * Whether `element` is clipped by any overflow-clipping ancestor (or the
 * viewport when `includeViewport` is true).
 */
export function elementClipped(
  element: HTMLElement,
  includeViewport: boolean,
): boolean {
  const rect = element.getBoundingClientRect();
  const style = getComputedStyle(element);
  const ring =
    style.outlineStyle === "none"
      ? 0
      : Math.max(
          0,
          (Number.parseFloat(style.outlineWidth) || 0) +
            (Number.parseFloat(style.outlineOffset) || 0),
        );
  let top = includeViewport ? 0 : Number.NEGATIVE_INFINITY;
  let left = includeViewport ? 0 : Number.NEGATIVE_INFINITY;
  let bottom = includeViewport ? window.innerHeight : Number.POSITIVE_INFINITY;
  let right = includeViewport ? window.innerWidth : Number.POSITIVE_INFINITY;
  for (let owner = element.parentElement; owner; owner = owner.parentElement) {
    const overflow = getComputedStyle(owner);
    const clipsY = clipsOverflow(overflow.overflowY);
    const clipsX = clipsOverflow(overflow.overflowX);
    if (!clipsX && !clipsY) continue;
    const box = owner.getBoundingClientRect();
    if (clipsY) {
      const edge = box.top + owner.clientTop;
      top = Math.max(top, edge);
      bottom = Math.min(bottom, edge + owner.clientHeight);
    }
    if (clipsX) {
      const edge = box.left + owner.clientLeft;
      left = Math.max(left, edge);
      right = Math.min(right, edge + owner.clientWidth);
    }
  }
  return (
    rect.top - ring < top - 0.5 ||
    rect.bottom + ring > bottom + 0.5 ||
    rect.left - ring < left - 0.5 ||
    rect.right + ring > right + 0.5
  );
}

const VIEWPORT_GUTTER_REM = 0.5;
const FLOATING_LABEL_WIDTH_REM = 15;

export function rootRem(): number {
  return (
    Number.parseFloat(getComputedStyle(document.documentElement).fontSize) || 1
  );
}

/**
 * The chrome that bounds where the floating label may sit. Its size changes without a
 * scroll or resize (a comment grows the marker lane; the Player grows to its
 * expanded form), so the overlay observes each one.
 */
const FLOAT_BOUNDS_SELECTORS = [".marker-lane", ".stage-frame-player"];
export const floatBounds = FLOAT_BOUNDS_SELECTORS.map(
  (selector) => () => document.querySelector(selector),
);

function targetPx(token: string): number {
  const targetRem = Number.parseFloat(
    getComputedStyle(document.documentElement).getPropertyValue(token),
  );
  return targetRem * rootRem();
}

export function touchTargetPx(): number {
  return targetPx("--touch-min");
}

export function pendingHitMinPx(coarse: boolean): number {
  return targetPx(coarse ? "--touch-min" : "--target-min");
}

/** Where the floating label may reach on the inline end: the viewport, or the Inspector column's edge (#1696). */
function floatRight(): number {
  return (
    document.querySelector(".bottom-sheet--column")?.getBoundingClientRect()
      .left ?? window.innerWidth
  );
}

export function viewportPosition(anchor: HTMLElement): {
  left: number;
  top: number;
} {
  const bounds = anchor.getBoundingClientRect();
  const rem = rootRem();
  const gutter = VIEWPORT_GUTTER_REM * rem;
  const width = FLOATING_LABEL_WIDTH_REM * rem;
  const left = Math.min(
    Math.max(gutter, bounds.left),
    Math.max(gutter, floatRight() - width - gutter),
  );
  const top = Math.min(
    Math.max(gutter, bounds.top),
    Math.max(gutter, window.innerHeight - 8 * rem - gutter),
  );
  return { left, top };
}

import { DEFAULT_REM_PX } from "../system/rulerMath";

/** A zero-height box one rem wide: it resizes when the root text size changes, which `resize` does not report. */
export function makeRemProbe(): HTMLElement {
  const el = document.createElement("div");
  el.setAttribute("aria-hidden", "true");
  el.style.cssText =
    "position:absolute;visibility:hidden;pointer-events:none;inline-size:1rem;block-size:0";
  return el;
}

/** `--touch-min` is 2.75 rem where a stylesheet does not define it (jsdom). */
const FALLBACK_TOUCH_MIN_REM = 2.75;

/** The root font size in px, for room figured in rem. */
export function rootFontPx(): number {
  const size = Number.parseFloat(
    getComputedStyle(document.documentElement).fontSize,
  );
  return size > 0 ? size : DEFAULT_REM_PX;
}

/** `--touch-min` in px at the current root font size. */
export function touchMinPx(): number {
  const rem = Number.parseFloat(
    getComputedStyle(document.documentElement).getPropertyValue("--touch-min"),
  );
  return (rem > 0 ? rem : FALLBACK_TOUCH_MIN_REM) * rootFontPx();
}

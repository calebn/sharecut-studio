import { rootFontPx } from "./rootFont";

const CRAMPED_REM = 22;

/** The viewport height in root em, so large text counts: a rem media query ignores a root font size set by the page. */
export function viewportRem(): number {
  const size = Number.parseFloat(
    getComputedStyle(document.documentElement).fontSize,
  );
  return window.innerHeight / (size > 0 ? size : 16);
}

/** Text at 200% and up, where phone sheets give up room they keep otherwise. */
export const LARGE_TEXT_ROOT_PX = 32;

/** Whether the screen is so short, in rem, that a pinned footer or a partial sheet leaves a form no height. */
export const isCrampedScreen = () => viewportRem() < CRAMPED_REM;

/**
 * Large text on a small phone: the Inspector takes the whole screen. The room
 * left under the chrome is not the test, because a compact header must not
 * bring back a partial sheet. A phone held sideways at default text is short
 * too, but keeps its sheet.
 */
export const isCrampedAtLargeText = () =>
  rootFontPx() >= LARGE_TEXT_ROOT_PX && isCrampedScreen();

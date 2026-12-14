const CRAMPED_REM = 22;

/** The viewport height in root em, so large text counts: a rem media query ignores a root font size set by the page. */
export function viewportRem(): number {
  const size = Number.parseFloat(
    getComputedStyle(document.documentElement).fontSize,
  );
  return window.innerHeight / (size > 0 ? size : 16);
}

/**
 * Whether the screen is so short, in rem, that a phone sheet cannot share it
 * (large text on a small phone). The room left under the chrome is not the
 * test: a compact header must not bring back a partial sheet.
 */
export const isCrampedScreen = () => viewportRem() < CRAMPED_REM;

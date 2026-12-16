/**
 * Keeps a selected target in view above the phone Inspector sheet: the sheet
 * covers the lower part of a phone held upright, so the scroller (the timeline
 * or the Script) moves the target up and gets bottom padding as deep as the
 * sheet covers it.
 */

import { GRIP_REACH_REM } from "../../system/handleHintPlace";
import { inspectorSheetPanel, inspectorSheetTop } from "../../ui/compactSheet";
import { pinnedChromeBottom } from "../../utils/timelineChrome";

/** A phone held sideways: the same short-screen line the sheets use. */
export const SHORT_SCREEN_MQ = "(max-height: 40rem)";
/** Gap kept between the selected target and the sheet (px). */
const KEEP_CLEAR_PX = 8;

const SCROLLERS = ".timeline-scroll, .sys-script-body";

/**
 * Scrolls the elements `locate` matches, inside their scroller, clear of the
 * Inspector sheet; the scroller gets bottom padding as deep as the sheet covers
 * it, so a target on the last lane or line can still rise above it. Several
 * matches (a range of words) are kept clear as one block. Once the sheet
 * reaches the top of the Script body no scroll could clear the target, so the
 * Script gets the padding but is not scrolled further.
 */
export function keepTargetClear(locate: string): void {
  const targets = document.querySelectorAll(locate);
  const first = targets[0];
  const last = targets[targets.length - 1];
  const scroller = first?.closest<HTMLElement>(SCROLLERS);
  const panel = inspectorSheetPanel();
  const sheetTop = inspectorSheetTop();
  if (!first || !last || !scroller || !panel || sheetTop === null) return;
  const box = scroller.getBoundingClientRect();
  const inScript = scroller.matches(".sys-script-body");
  scroller.style.setProperty(
    "--sheet-clearance",
    `${Math.max(0, Math.round(box.bottom - sheetTop))}px`,
  );
  if (inScript && sheetTop - KEEP_CLEAR_PX <= box.top) return;
  const chrome = inScript ? box.top : pinnedChromeBottom(scroller);
  const top = first.getBoundingClientRect().top;
  const bottom = last.getBoundingClientRect().bottom;
  const gripReach = inScript
    ? GRIP_REACH_REM *
      Number.parseFloat(getComputedStyle(document.documentElement).fontSize)
    : 0;
  const delta = Math.min(
    bottom - (sheetTop - KEEP_CLEAR_PX - gripReach),
    top - chrome,
  );
  if (delta > 0) scroller.scrollTop += delta;
}

export function clearClearance(): void {
  for (const scroller of document.querySelectorAll<HTMLElement>(SCROLLERS)) {
    scroller.style.removeProperty("--sheet-clearance");
  }
}

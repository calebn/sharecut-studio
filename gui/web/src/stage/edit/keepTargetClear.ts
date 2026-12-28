/**
 * Keeps a selected target in view above the phone Inspector sheet: the sheet
 * covers the lower part of a phone held upright, so the scroller (the timeline
 * or the Script) moves the target up and gets bottom padding as deep as the
 * sheet covers it.
 */

import { GRIP_REACH_REM } from "../../system/handleHintPlace";
import { stickyFindHeight } from "../../system/scriptReading";
import { inspectorSheetPanel, inspectorSheetTop } from "../../ui/compactSheet";
import { pinnedChromeBottom } from "../../utils/timelineChrome";

/** A phone held sideways: the same short-screen line the sheets use. */
export const SHORT_SCREEN_MQ = "(max-height: 40rem)";
/** Gap kept between the selected target and the sheet (px). */
const KEEP_CLEAR_PX = 8;

const SCROLLERS = ".timeline-scroll, .sys-script-body";

const HEADER_YIELDS = "data-header-yields";

function gripReachPx(): number {
  return (
    GRIP_REACH_REM *
    Number.parseFloat(getComputedStyle(document.documentElement).fontSize)
  );
}

function releaseScriptHeaders(): void {
  for (const script of document.querySelectorAll(`[${HEADER_YIELDS}]`)) {
    script.removeAttribute(HEADER_YIELDS);
  }
}

function yieldScriptHeader(
  scroller: HTMLElement,
  word: Element,
  panel: HTMLElement,
  sheetTop: number,
): boolean {
  releaseScriptHeaders();
  const script = scroller.closest(".sys-script");
  const header = script?.querySelector(":scope > .sys-script-header");
  if (!script || !header || panel.dataset.detent !== "half") return false;
  const room = sheetTop - KEEP_CLEAR_PX - script.getBoundingClientRect().top;
  const need = word.getBoundingClientRect().height + gripReachPx();
  if (room < need || room - header.getBoundingClientRect().height >= need) {
    return false;
  }
  script.setAttribute(HEADER_YIELDS, "");
  return true;
}

/**
 * Scrolls the elements `locate` matches, inside their scroller, clear of the
 * Inspector sheet; the scroller gets bottom padding as deep as the sheet covers
 * it, so a target on the last lane or line can still rise above it. Several
 * matches (a range of words) are kept clear as one block. Once the sheet
 * reaches the top of the Script body no scroll could clear the target, so the
 * Script gets the padding but is not scrolled further.
 */
export function keepTargetClear(locate: string): boolean {
  const targets = document.querySelectorAll(locate);
  const first = targets[0];
  const last = targets[targets.length - 1];
  const scroller = first?.closest<HTMLElement>(SCROLLERS);
  const panel = inspectorSheetPanel();
  const sheetTop = inspectorSheetTop();
  if (!first || !last || !scroller || !panel || sheetTop === null) {
    releaseScriptHeaders();
    return false;
  }
  const inScript = scroller.matches(".sys-script-body");
  const yielded =
    inScript && yieldScriptHeader(scroller, last, panel, sheetTop);
  const box = scroller.getBoundingClientRect();
  const pane = scroller.closest(".sys-script")?.getBoundingClientRect();
  const shownBottom = Math.min(box.bottom, pane?.bottom ?? box.bottom);
  scroller.style.setProperty(
    "--sheet-clearance",
    `${Math.max(0, Math.round(shownBottom - sheetTop))}px`,
  );
  const chrome = inScript
    ? box.top + stickyFindHeight(scroller)
    : pinnedChromeBottom(scroller);
  if (inScript && sheetTop - KEEP_CLEAR_PX <= chrome) return yielded;
  const match = inScript
    ? scroller.querySelector('[data-found="current"]')
    : null;
  const top = (match ?? first).getBoundingClientRect().top;
  const bottom = (match ?? last).getBoundingClientRect().bottom;
  const gripReach = inScript ? gripReachPx() : 0;
  const delta = Math.min(
    bottom - (sheetTop - KEEP_CLEAR_PX - gripReach),
    top - chrome,
  );
  if (delta > 0 || (match && top < chrome)) scroller.scrollTop += delta;
  return yielded;
}

export function clearClearance(): void {
  releaseScriptHeaders();
  for (const scroller of document.querySelectorAll<HTMLElement>(SCROLLERS)) {
    scroller.style.removeProperty("--sheet-clearance");
  }
}

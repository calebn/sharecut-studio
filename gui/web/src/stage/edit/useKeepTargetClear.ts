/**
 * The phone Inspector sheet covers the lower part of a phone held upright, so
 * while it is open for a timeline target (a clip, a pending edit, an envelope
 * point, a chapter or an automatic-reduction band) or for Script words, this
 * scrolls the target above the sheet when it opens, when it changes height (a
 * detent, a rotation), when the bands arrive, and when another word or range is
 * picked. Once the sheet reaches the top of the Script body the Script is not
 * scrolled further for it, and lowering the sheet reveals the word. A timeline
 * drag leaves the page where it is until release.
 */
import { useLayoutEffect, useState, useSyncExternalStore } from "react";
import { clipBleedSession } from "../../edit/clipBleedSession";
import type { Selection } from "../../types/project";
import { inspectorSheetPanel } from "../../ui/compactSheet";
import { useResizeObserver } from "../../ui/useResizeObserver";
import { clearClearance, keepTargetClear } from "./keepTargetClear";

/** Selector of the band `selection` names, or of its clip before a band is picked. */
export function bandLocator(selection: Selection): string | null {
  if (selection?.kind !== "bleedAttenuation") return null;
  return selection.regionKey
    ? `[data-hit-kind="bleed-attenuation"][data-hit-id=${JSON.stringify(selection.regionKey)}]`
    : `[data-clip-id=${JSON.stringify(selection.id)}]`;
}

/** Selector of an applied automatic mute target on its track lane. */
export function appliedMuteLocator(selection: Selection): string | null {
  if (selection?.kind !== "appliedMute") return null;
  return `.lane-row[data-track-id=${JSON.stringify(selection.trackId)}] [data-applied-mute-id=${JSON.stringify(selection.id)}]`;
}

/** Selector of the selected Script words (a range keeps all of them marked). */
export function scriptLocator(selection: Selection): string | null {
  return selection?.kind === "transcriptRange" || selection?.kind === "range"
    ? ".sys-script-body [data-selected]"
    : null;
}

/** Changes when another word or range is picked, which the locator cannot tell. */
export function scriptRevealKey(selection: Selection): string | null {
  return scriptLocator(selection) ? JSON.stringify(selection) : null;
}

function scriptBodyOf(locate: string | null): HTMLElement | null {
  return locate
    ? (document
        .querySelector(locate)
        ?.closest<HTMLElement>(".sys-script-body") ?? null)
    : null;
}

export function useKeepTargetClear(
  locate: string | null,
  paused = false,
  key: string | null = null,
): boolean {
  const [headerYields, setHeaderYields] = useState(false);
  // The bands render once the session reads them; a new read re-aims the scroll.
  const snapshot = useSyncExternalStore(
    clipBleedSession.subscribe,
    clipBleedSession.getSnapshot,
    clipBleedSession.getSnapshot,
  );
  const active = locate !== null && !paused;
  useLayoutEffect(() => {
    if (active && locate) setHeaderYields(keepTargetClear(locate));
  }, [active, locate, snapshot, key]);
  useLayoutEffect(() => {
    if (!locate) return;
    return clearClearance;
  }, [locate]);
  useResizeObserver(
    [inspectorSheetPanel, () => scriptBodyOf(locate)],
    () => {
      if (active && locate) setHeaderYields(keepTargetClear(locate));
    },
    active,
  );
  return locate !== null && headerYields;
}

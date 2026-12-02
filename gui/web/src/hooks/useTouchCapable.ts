import { ANY_COARSE_QUERY } from "../utils/pointerCapability";
import {
  matchesMedia,
  mediaQuerySubscription,
  useMediaQueryStore,
} from "./useMediaQueryStore";

/** A touch pointerdown seen this page life. Never goes back to false. */
let touchSeen = false;
const listeners = new Set<() => void>();
let installed = false;

function install() {
  if (installed || typeof window === "undefined") return;
  installed = true;
  window.addEventListener(
    "pointerdown",
    (event) => {
      if (event.pointerType !== "touch" || touchSeen) return;
      touchSeen = true;
      for (const notify of listeners) notify();
    },
    { capture: true, passive: true },
  );
}

const subscribe = mediaQuerySubscription([ANY_COARSE_QUERY], (onChange) => {
  install();
  listeners.add(onChange);
  return () => listeners.delete(onChange);
});

const snapshot = () => touchSeen || matchesMedia(ANY_COARSE_QUERY, false);

/**
 * True on a device that can be touched: any coarse pointer, or a touch seen this
 * session (covers touch screens and emulators that under-report). It is not the
 * last pointer, so a mouse move on a touch laptop or iPad never hides it.
 */
export function useTouchCapable(): boolean {
  return useMediaQueryStore(subscribe, snapshot, () => false);
}

/** Tests only: forget a seen touch. */
export function resetTouchSeenForTests(): void {
  touchSeen = false;
}

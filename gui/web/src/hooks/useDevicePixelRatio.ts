import {
  mediaQuerySubscription,
  useMediaQueryStore,
} from "./useMediaQueryStore";

function currentDpr(): number {
  const dpr = typeof window === "undefined" ? 1 : window.devicePixelRatio;
  return Number.isFinite(dpr) && dpr > 0 ? dpr : 1;
}

/**
 * A `(resolution: <dpr>dppx)` query through `mediaQuerySubscription`,
 * re-armed for the new DPR on every change: it fires when the page moves to
 * a screen with another DPR. Browser zoom also fires `resize`.
 */
const dprListeners = new Set<() => void>();
let stopWatchingDpr: (() => void) | null = null;

function notifyDprListeners(): void {
  for (const listener of dprListeners) {
    listener();
  }
}

function subscribeDpr(onChange: () => void): () => void {
  dprListeners.add(onChange);
  if (stopWatchingDpr === null) {
    let disarm = () => {};
    const arm = () => {
      disarm();
      disarm = mediaQuerySubscription([`(resolution: ${currentDpr()}dppx)`])(
        fire,
      );
    };
    const fire = () => {
      arm();
      notifyDprListeners();
    };
    arm();
    window.addEventListener("resize", notifyDprListeners);
    stopWatchingDpr = () => {
      disarm();
      window.removeEventListener("resize", notifyDprListeners);
    };
  }
  return () => {
    dprListeners.delete(onChange);
    if (dprListeners.size === 0 && stopWatchingDpr !== null) {
      stopWatchingDpr();
      stopWatchingDpr = null;
    }
  };
}

/** `window.devicePixelRatio`, kept live across browser zoom and screens. */
export function useDevicePixelRatio(): number {
  return useMediaQueryStore(subscribeDpr, currentDpr, () => 1);
}

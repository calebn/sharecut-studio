import { GHOST_CLICK_MS } from "../hooks/gestureConstants";
import { allowsGhostPickerClick, type GhostPickerScope } from "./chipGesture";
import type { HitPoint } from "./hitCandidates";
import { isReplayed, replayClick, replayPointer } from "./hitReplay";

export interface HitClickGate {
  openGhostWindow: (scope?: GhostPickerScope) => void;
  setGhostScope: (scope: GhostPickerScope) => void;
  suppressUntilAllLift: () => void;
  resetOnFreshDown: () => void;
  cancelClicks: (pointerId?: number) => void;
  deferClick: (element: Element, source: PointerEvent, at: HitPoint) => void;
  scheduleRedirect: (tap: Element, source: PointerEvent, at: HitPoint) => void;
  replaceClick: (
    element: Element,
    source: PointerEvent,
    at: HitPoint,
    tap: boolean,
  ) => void;
  tapOn: (
    element: Element,
    down: PointerEvent,
    up: PointerEvent,
    at: HitPoint,
  ) => void;
  handleClick: (event: MouseEvent) => void;
  claimsClick: (event: Event) => boolean;
}

/**
 * Coordinates ghost-click suppression, deferred click replay, and surface-to-mark
 * click redirects for routed pointer interactions.
 */
export function createHitClickGate(createItemAttr: string): HitClickGate {
  let suppressClickUntil = 0;
  let ghostScope: GhostPickerScope = "normal";
  let redirectedUntil = 0;
  let redirect: {
    tap: Element;
    source: PointerEvent;
    at: HitPoint;
    timer: ReturnType<typeof setTimeout>;
  } | null = null;
  const pendingClicks = new Map<ReturnType<typeof setTimeout>, number>();

  const openGhostWindow = (scope: GhostPickerScope = "normal") => {
    suppressClickUntil = Date.now() + GHOST_CLICK_MS;
    ghostScope = scope;
  };

  const cancelClicks = (pointerId?: number) => {
    if (
      redirect &&
      (pointerId == null || redirect.source.pointerId === pointerId)
    ) {
      redirect = null;
    }
    for (const [timer, owner] of pendingClicks) {
      if (pointerId != null && pointerId !== owner) continue;
      clearTimeout(timer);
      pendingClicks.delete(timer);
    }
  };

  const deferClick = (element: Element, source: PointerEvent, at: HitPoint) => {
    const timer = setTimeout(() => {
      pendingClicks.delete(timer);
      replayClick(element, source, at);
    }, 0);
    pendingClicks.set(timer, source.pointerId);
  };

  const replaceClick = (
    element: Element,
    source: PointerEvent,
    at: HitPoint,
    tap: boolean,
  ) => {
    openGhostWindow();
    if (tap) deferClick(element, source, at);
  };

  return {
    openGhostWindow,
    setGhostScope(scope) {
      ghostScope = scope;
    },
    suppressUntilAllLift() {
      // No click belongs to a pinch: a finger lifting before the other is not
      // a tap. The window closes once the last finger lifts.
      suppressClickUntil = Number.POSITIVE_INFINITY;
      ghostScope = "normal";
    },
    resetOnFreshDown() {
      suppressClickUntil = 0;
      ghostScope = "normal";
      redirectedUntil = 0;
      if (redirect) {
        clearTimeout(redirect.timer);
        pendingClicks.delete(redirect.timer);
        redirect = null;
      }
    },
    cancelClicks,
    deferClick,
    scheduleRedirect(tap, source, at) {
      const timer = setTimeout(() => {
        pendingClicks.delete(timer);
        redirect = null;
        replayClick(tap, source, at);
      }, GHOST_CLICK_MS);
      pendingClicks.set(timer, source.pointerId);
      redirect = { tap, source, at, timer };
      redirectedUntil = Date.now() + GHOST_CLICK_MS;
    },
    replaceClick,
    tapOn(element, down, up, at) {
      replayPointer("pointerdown", element, down, at);
      replayPointer("pointerup", element, up, at);
      replaceClick(element, up, at, true);
    },
    handleClick(event) {
      if (redirect && !isReplayed(event)) {
        const { tap, source, at, timer } = redirect;
        redirect = null;
        clearTimeout(timer);
        pendingClicks.delete(timer);
        if (!(event.target instanceof Node && tap.contains(event.target))) {
          replayClick(tap, source, at);
        }
      }
      if (isReplayed(event)) return;
      if (Date.now() >= suppressClickUntil) {
        ghostScope = "normal";
        return;
      }
      if (allowsGhostPickerClick(event, ghostScope, createItemAttr)) return;
      suppressClickUntil = 0;
      ghostScope = "normal";
      event.stopPropagation();
      event.preventDefault();
    },
    claimsClick(event) {
      if (isReplayed(event) || Date.now() >= redirectedUntil) return false;
      redirectedUntil = 0;
      return true;
    },
  };
}

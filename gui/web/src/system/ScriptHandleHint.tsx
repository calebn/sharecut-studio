import {
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { CoachHint } from "./CoachTip";
import { CoachTipBubble } from "./CoachTipBubble";
import { GRIP_REACH_REM, placeHandleHint } from "./handleHintPlace";
import type { HandlePlaces } from "./useScriptHandles";

/**
 * Under the end grip's knob, above the start grip's, or pinned inside what is
 * on screen. It hangs off the pane, not inside the scrolling body, so a body
 * only a few lines tall (a landscape tablet) does not clip it. With no room
 * at all it frees the slot unseen, so it is neither shown nor used up.
 */
export function HandleHint({
  hint,
  places,
  body,
  exclude,
}: {
  hint: CoachHint;
  places: HandlePlaces;
  body: RefObject<HTMLElement | null>;
  exclude: RefObject<HTMLElement | null>;
}) {
  const bubble = useRef<HTMLSpanElement>(null);
  const [at, setAt] = useState<{ top: number; left: number } | null>(null);
  const { onRelease } = hint;
  const place = useCallback(() => {
    const el = body.current;
    const tip = bubble.current;
    const pane = el?.closest<HTMLElement>(".sys-script");
    if (!el || !tip || !pane) return;
    const rem = Number.parseFloat(
      getComputedStyle(document.documentElement).fontSize,
    );
    const paneBox = pane.getBoundingClientRect();
    const bodyBox = el.getBoundingClientRect();
    const viewTop = Math.max(0, paneBox.top);
    const viewBottom = Math.min(paneBox.bottom, window.innerHeight);
    // The grips in the pane's own space: the body's offset in, its scroll out.
    const dy = bodyBox.top - paneBox.top - el.scrollTop;
    const dx = bodyBox.left - paneBox.left - el.scrollLeft;
    const band = (b: { y: number; height: number }) => ({
      y: b.y + dy,
      height: b.height,
    });
    const placeFrom = (from: number) =>
      placeHandleHint({
        start: band(places.start),
        end: band(places.end),
        view: {
          top: from - paneBox.top,
          height: Math.max(0, viewBottom - from),
        },
        tipHeight: tip.offsetHeight,
        reach: GRIP_REACH_REM * rem,
        gap: 0.25 * rem,
      });
    let top = placeFrom(viewTop);
    const left = Math.max(
      0,
      Math.min(places.end.x + dx, pane.clientWidth - tip.offsetWidth),
    );
    const blocking = exclude.current?.getBoundingClientRect();
    if (
      top !== null &&
      blocking &&
      paneBox.left + left < blocking.right &&
      paneBox.left + left + tip.offsetWidth > blocking.left &&
      paneBox.top + top < blocking.bottom &&
      paneBox.top + top + tip.offsetHeight > blocking.top
    ) {
      top = placeFrom(Math.max(viewTop, blocking.bottom));
    }
    if (top === null) {
      setAt(null);
      onRelease?.();
      return;
    }
    setAt((prev) =>
      prev && prev.top === top && prev.left === left ? prev : { top, left },
    );
  }, [places, body, onRelease, exclude]);
  useLayoutEffect(place, [place]);
  useEffect(() => {
    const el = body.current;
    el?.addEventListener("scroll", place, { passive: true });
    return () => el?.removeEventListener("scroll", place);
  }, [body, place]);
  return (
    <CoachTipBubble
      ref={bubble}
      className="sys-coach-tip--at"
      text={hint.text}
      onClose={hint.onDismiss}
      style={{
        insetInlineStart: "auto",
        left: `${at?.left ?? 0}px`,
        insetBlockStart: `${at?.top ?? 0}px`,
        visibility: at === null ? "hidden" : undefined,
      }}
    />
  );
}

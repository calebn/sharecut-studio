import { useEffect } from "react";

const PAN_EPSILON_PX = 1;
const ZOOM_EPSILON = 0.01;
const SETTLE_MS = 1500;
const RESET_SCROLL = Symbol("reset scroll");
type PanKey = string | typeof RESET_SCROLL | null;

function fieldFocused(): boolean {
  const focused = document.activeElement;
  return (
    focused instanceof HTMLElement &&
    (focused.isContentEditable ||
      /^(INPUT|TEXTAREA|SELECT)$/.test(focused.tagName))
  );
}

function clear(root: HTMLElement): void {
  delete root.dataset.viewportPan;
  root.style.removeProperty("--viewport-pan-top");
  root.style.removeProperty("--viewport-pan-height");
}

function panKey(viewport: VisualViewport): PanKey {
  if (
    viewport.offsetTop <= PAN_EPSILON_PX ||
    viewport.scale > 1 + ZOOM_EPSILON ||
    document.documentElement.dataset.keyboard === "open" ||
    fieldFocused()
  ) {
    return null;
  }
  // After rotation the iOS Home Screen app can report the status bar offset
  // as both page scroll and pan. Reset the scroll once to align the
  // full-height frame with its tap targets.
  if (
    "standalone" in navigator &&
    navigator.standalone === true &&
    Math.abs(window.scrollY - viewport.offsetTop) <= PAN_EPSILON_PX &&
    Math.abs(window.innerHeight - viewport.height) <= PAN_EPSILON_PX
  ) {
    return RESET_SCROLL;
  }
  return `${viewport.offsetTop}px ${viewport.height}px`;
}

function apply(key: PanKey): void {
  const root = document.documentElement;
  if (key === null || key === RESET_SCROLL) {
    clear(root);
    if (key === RESET_SCROLL) window.scrollTo(0, 0);
    return;
  }
  const [top, height] = key.split(" ");
  if (top === undefined || height === undefined) return;
  root.dataset.viewportPan = "on";
  root.style.setProperty("--viewport-pan-top", top);
  root.style.setProperty("--viewport-pan-height", height);
}

/**
 * After a rotation Safari leaves the visual viewport `offsetTop` below the layout
 * top for 3 to 20 s, with no page scroll to undo it, so the fixed shell's top rows
 * sit off screen (#1761). Publish a pan that no keyboard, pinch zoom or focused
 * field explains; `stage-frame.css` moves the shell to the visible band. Safari starts
 * and ends the pan without an event, so after any trigger a frame loop re-reads it
 * while a pan is engaged and for `SETTLE_MS` after, and writes only on a change.
 * A frame runs after the event, so `useKeyboardInset` has already run.
 * The pan moves the shell by offsets, not a transform: portaled menus already
 * place themselves from `visualViewport.offsetTop`, so a transformed body would
 * count it twice.
 */
export function useViewportPan(): void {
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    let frame: number | null = null;
    let deadline = 0;
    let published = panKey(viewport);
    const tick = (timestamp: number) => {
      frame = null;
      const next = panKey(viewport);
      if (next !== published) {
        published = next;
        apply(next);
      }
      if (typeof next === "string" || timestamp < deadline)
        frame = requestAnimationFrame(tick);
    };
    const kick = () => {
      deadline = performance.now() + SETTLE_MS;
      if (frame === null) frame = requestAnimationFrame(tick);
    };
    const targets: [EventTarget, string, AddEventListenerOptions?][] = [
      [viewport, "resize"],
      [viewport, "scroll"],
      [document, "focusin"],
      [document, "focusout"],
      [window, "orientationchange"],
      [window, "resize"],
      [document, "visibilitychange"],
      [document, "pointerup", { capture: true, passive: true }],
    ];
    for (const [target, type, options] of targets) {
      target.addEventListener(type, kick, options);
    }
    apply(published);
    kick();
    return () => {
      for (const [target, type, options] of targets) {
        target.removeEventListener(type, kick, options);
      }
      if (frame !== null) cancelAnimationFrame(frame);
      clear(document.documentElement);
    };
  }, []);
}

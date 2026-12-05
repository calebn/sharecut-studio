import {
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import type { CoachHint } from "../system/CoachTip";
import { CoachTipBubble } from "../system/CoachTipBubble";
import { useResizeObserver } from "../ui/useResizeObserver";
import type { HitPoint } from "./hitCandidates";
import {
  cornerObstacles,
  floatingCorner,
  placeTrimHint,
  visibleLanes,
} from "./trimHintPlace";

const MARGIN_REM = 0.5;
const GAP_REM = 0.25;
const HANDLE_REM = 0.5;

type Spot = { left: number; top: number; maxWidth: number };

const stop = (e: { stopPropagation: () => void }) => e.stopPropagation();

/** Fixed to the screen, outside the clip: the ruler or a lane would hide a tip drawn inside the lanes. */
export function TrimHint({
  anchor,
  hint,
}: {
  anchor: RefObject<HTMLElement | null>;
  hint: CoachHint;
}) {
  return <TimelineCoachHint anchor={anchor} hint={hint} />;
}

/** A timeline coach tip shares the same screen bounds and corner avoidance.
 * A point is relative to the hit element, so scrolling keeps the tip with it. */
export function TimelineCoachHint({
  anchor,
  hint,
  point,
}: {
  anchor: RefObject<Element | null>;
  hint: CoachHint;
  point?: HitPoint;
}) {
  const bubble = useRef<HTMLSpanElement>(null);
  const [spot, setSpot] = useState<Spot | null>(null);
  const { onRelease } = hint;
  const place = useCallback(() => {
    const target = anchor.current;
    const tip = bubble.current;
    if (!target || !tip) return;
    if (!target.isConnected) {
      onRelease?.();
      return;
    }
    const rem = Number.parseFloat(
      getComputedStyle(document.documentElement).fontSize,
    );
    const view = visibleLanes(target, MARGIN_REM * rem);
    const maxWidth = Math.min(15 * rem, view.right - view.left);
    tip.style.maxInlineSize = `${maxWidth}px`;
    const size = tip.getBoundingClientRect();
    const rect = target.getBoundingClientRect();
    const x = rect.left + (point?.x ?? 0);
    const y = rect.top + (point?.y ?? 0);
    // Markers are in the routed region too, just above the visible tracks.
    // Keep their cue beneath the marker lane rather than covering its buttons.
    const tapY = target.closest(".marker-lane") ? Math.max(y, view.top) : y;
    const at = placeTrimHint({
      clip: point ? { left: x, right: x, top: tapY, bottom: tapY } : rect,
      view,
      tip: { width: size.width, height: size.height },
      handle: point ? 0 : HANDLE_REM * rem,
      gap: GAP_REM * rem,
      obstacles: cornerObstacles(target),
    });
    if (at === null) {
      setSpot(null);
      onRelease?.();
      return;
    }
    setSpot((prev) =>
      prev &&
      prev.left === at.left &&
      prev.top === at.top &&
      prev.maxWidth === maxWidth
        ? prev
        : { ...at, maxWidth },
    );
  }, [anchor, onRelease, point]);
  useResizeObserver(
    () => (anchor.current ? floatingCorner(anchor.current) : null),
    place,
  );
  const close = () => {
    const target = point
      ? anchor.current?.closest<HTMLElement>("button, [tabindex]")
      : anchor.current?.querySelector<HTMLElement>(".clip-hit");
    target?.focus({ preventScroll: true });
    hint.onDismiss();
  };
  useLayoutEffect(place);
  useEffect(place, [place]);
  useEffect(() => {
    const scroller = anchor.current?.closest(".timeline-scroll");
    scroller?.addEventListener("scroll", place, { passive: true });
    window.addEventListener("resize", place);
    return () => {
      scroller?.removeEventListener("scroll", place);
      window.removeEventListener("resize", place);
    };
  }, [anchor, place]);
  return createPortal(
    <span
      role="presentation"
      style={{ display: "contents" }}
      onPointerDown={stop}
      onPointerMove={stop}
      onPointerUp={stop}
      onPointerCancel={stop}
      onClick={stop}
      onDoubleClick={stop}
    >
      <CoachTipBubble
        ref={bubble}
        text={hint.text}
        placement="below"
        onClose={close}
        style={{
          position: "fixed",
          zIndex: "var(--z-timeline-popover)",
          right: "auto",
          bottom: "auto",
          left: spot?.left ?? 0,
          top: spot?.top ?? 0,
          maxInlineSize: spot?.maxWidth,
          visibility: spot ? undefined : "hidden",
        }}
      />
    </span>,
    anchor.current?.closest("main") ?? document.body,
  );
}

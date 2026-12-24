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
import { useStyleObserver } from "../ui/useStyleObserver";
import type { HitPoint } from "./hitCandidates";
import {
  belowFadeCorners,
  coachObstacleElements,
  coachObstacles,
  placeTrimHint,
  type TrimHintInput,
  trimInnerView,
  visibleLanes,
} from "./trimHintPlace";

const MARGIN_REM = 0.5;
const GAP_REM = 0.25;
const HANDLE_REM = 0.5;

type Spot = { left: number; top: number; maxWidth: number };

function fitTip(
  tip: HTMLElement,
  layout: Omit<TrimHintInput, "tip">,
  rem: number,
): Spot | null {
  const { view } = layout;
  const maxWidth = Math.min(15 * rem, view.right - view.left);
  if (maxWidth <= 0) return null;
  tip.style.maxInlineSize = `${maxWidth}px`;
  const { width, height } = tip.getBoundingClientRect();
  // A re-fit must keep the entire note and its dismiss control readable.
  if (
    tip.scrollWidth > tip.clientWidth + 1 ||
    tip.scrollHeight > tip.clientHeight + 1
  )
    return null;
  const at = placeTrimHint({ ...layout, tip: { width, height } });
  return at && { ...at, maxWidth };
}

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
    const rect = target.getBoundingClientRect();
    const x = rect.left + (point?.x ?? 0);
    const y = rect.top + (point?.y ?? 0);
    // Markers and camera shots are just above the visible tracks. Keep their
    // cue beneath the marker lane rather than covering its buttons.
    const tapY = target.closest(".marker-lane, .shot-lane")
      ? Math.max(y, view.top)
      : y;
    const layout = {
      clip: point ? { left: x, right: x, top: tapY, bottom: tapY } : rect,
      view,
      handle: point ? 0 : HANDLE_REM * rem,
      gap: GAP_REM * rem,
      obstacles: coachObstacles(target),
    };
    const fitWithin = (view: typeof layout.view): Spot | null => {
      const at = fitTip(tip, { ...layout, view }, rem);
      if (at || point) return at;
      const within = trimInnerView(target, view);
      if (within) {
        const narrowed = fitTip(tip, { ...layout, view: within }, rem);
        if (narrowed) return narrowed;
      }
      // Narrowing to the fade-to-fade span can wrap a large-text note
      // taller than the lanes. Try between the trim strips, below fades.
      const withinTop = belowFadeCorners(target);
      if (withinTop === null) return null;
      const stripView = trimInnerView(target, view, false) ?? view;
      return fitTip(tip, { ...layout, view: stripView, withinTop }, rem);
    };
    // A short screen's last lane can end a few pixels too soon for the margin:
    // the note may then sit flush with the lanes' bottom edge.
    const at =
      fitWithin(view) ??
      (point
        ? null
        : fitWithin({ ...view, bottom: view.bottom + MARGIN_REM * rem }));
    if (at === null) {
      setSpot(null);
      onRelease?.();
      return;
    }
    const next = at;
    setSpot((prev) =>
      prev &&
      prev.left === next.left &&
      prev.top === next.top &&
      prev.maxWidth === next.maxWidth
        ? prev
        : next,
    );
  }, [anchor, onRelease, point]);
  useResizeObserver(
    () =>
      anchor.current
        ? [
            anchor.current,
            anchor.current.closest(".timeline-scroll"),
            ...coachObstacleElements(anchor.current),
          ].filter((el): el is Element => el !== null)
        : [],
    place,
  );
  useStyleObserver(
    () =>
      anchor.current?.closest(".edit-workspace") ??
      anchor.current?.closest(".phone-edit-lanes, .edit-timeline-col"),
    () => (anchor.current ? coachObstacleElements(anchor.current) : []),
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

import { useRef } from "react";
import { HANDLE_DRAG_MIN_PX, TOUCH_SLOP_PX } from "../hooks/gestureConstants";
import { useDawStore } from "../state/dawStore";
import { edgeBounds, within } from "../system/dragBounds";
import { RULER_MIN_SELECTION, type RulerEdge } from "../system/Ruler";
import { useGrab } from "../system/useGrab";
import { clamp } from "../utils/math";
import { useRangeEdgeDrag } from "./rangeEdgeDrag";

const EDGES: readonly RulerEdge[] = ["start", "end"];

/**
 * The selected range's drag tabs on a lane (OVL-RANGE): a mouse or pen drags
 * either edge in the lanes as on the ruler band, with the same scope, minimum
 * and Escape. A finger stays with the gesture router (one finger moving
 * scrolls) and drags the ruler band's 44 px handles instead. The tabs are not
 * focusable: the ruler handles carry the keys and the slider semantics.
 */
export function RangeEdgeTabs({
  start,
  end,
  zoomPxPerSec,
}: {
  start: number;
  end: number;
  zoomPxPerSec: number;
}) {
  const sessionSec = useDawStore((s) => s.project?.timeline_duration_sec ?? 0);
  const edgeDrag = useRangeEdgeDrag(sessionSec);
  // The lane, not its left: the lanes can scroll mid-drag (a fixed playhead,
  // a trackpad), so each move measures it again, as the ruler does.
  const lane = useRef<Element | null>(null);
  const offset = useRef(0);
  const laneLeft = () => lane.current?.getBoundingClientRect().left ?? 0;

  const grab = useGrab<RulerEdge>({
    canGrab: (_edge, event) => {
      if (event.pointerType === "touch" || zoomPxPerSec <= 0) return false;
      lane.current = event.currentTarget.closest(".lane-inner");
      return lane.current != null;
    },
    slop: (_edge, event) =>
      event.pointerType === "pen" ? TOUCH_SLOP_PX : HANDLE_DRAG_MIN_PX,
    onStart: (edge, _pointer, press) => {
      if (!edgeDrag.start(edge)) return false;
      const at = edge === "start" ? start : end;
      offset.current = press.clientX - (laneLeft() + at * zoomPxPerSec);
      return true;
    },
    onMove: (edge, move) => {
      const seconds = clamp(
        (move.clientX - offset.current - laneLeft()) / zoomPxPerSec,
        0,
        sessionSec,
      );
      edgeDrag.drag(edge, {
        seconds: within(
          edgeBounds(edge, { start, end }, sessionSec, RULER_MIN_SELECTION),
          seconds,
        ),
      });
    },
    onEnd: (edge, committed) => {
      edgeDrag.end(edge, committed);
    },
  });

  return EDGES.map((edge) => {
    const handlers = grab.handlers(edge);
    return (
      <span
        key={edge}
        className="range-tab"
        data-edge={edge}
        aria-hidden
        {...handlers}
        onPointerDown={(event) => {
          if (event.pointerType === "touch") return;
          event.stopPropagation();
          handlers.onPointerDown(event);
        }}
        onClick={(event) => {
          event.stopPropagation();
          grab.consumeClick(event);
        }}
      />
    );
  });
}

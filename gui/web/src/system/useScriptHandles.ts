import {
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useState,
} from "react";
import { useResizeObserver } from "../ui/useResizeObserver";
import type { CoachHint } from "./CoachTip";
import type { HandlePlace } from "./SelectionHandles";
import type { Measured, ScriptLive } from "./scriptLive";
import {
  type ScriptPiece,
  type ScriptSpan,
  type ScriptStop,
  stopContaining,
  type WordsSelection,
} from "./scriptPieces";
import { dragEdge, type HandleEdge, nearestStop } from "./scriptSelection";

export type HandlePlaces = { start: HandlePlace; end: HandlePlace };

/** Where the grips go, in the body's own scrolling space: the start's first line and the end's last. Null while an end is not drawn. */
function placeHandles(
  body: HTMLElement | null,
  startEl: HTMLElement | undefined,
  endEl: HTMLElement | undefined,
): HandlePlaces | null {
  if (!body || !startEl || !endEl) return null;
  const origin = body.getBoundingClientRect();
  const first = startEl.getClientRects()[0] ?? startEl.getBoundingClientRect();
  const lines = endEl.getClientRects();
  const last = lines[lines.length - 1] ?? endEl.getBoundingClientRect();
  const at = (r: DOMRect, x: number) => ({
    x: x - origin.left + body.scrollLeft,
    y: r.top - origin.top + body.scrollTop,
    height: r.height,
  });
  const rtl = (el: HTMLElement) => getComputedStyle(el).direction === "rtl";
  return {
    start: at(first, rtl(startEl) ? first.right : first.left),
    end: at(last, rtl(endEl) ? last.left : last.right),
  };
}

const samePlace = (a: HandlePlaces | null, b: HandlePlaces | null) =>
  a === b ||
  (a !== null &&
    b !== null &&
    (["start", "end"] as const).every(
      (edge) =>
        a[edge].x === b[edge].x &&
        a[edge].y === b[edge].y &&
        a[edge].height === b[edge].height,
    ));

/** Places the two grips of a words selection and moves their edge when one is dragged. */
export function useScriptHandles({
  bodyRef,
  headerInBody,
  registryRef,
  liveRef,
  grabbedRef,
  measure,
  captureReadingPosition,
  stops,
  span,
  piecesByTurn,
  layout,
  enabled,
  handleHint,
}: {
  bodyRef: RefObject<HTMLDivElement | null>;
  headerInBody: () => Element | null | undefined;
  registryRef: RefObject<Map<number, HTMLElement>>;
  liveRef: RefObject<ScriptLive>;
  /** The words a handle drag started from, put back by Esc. Null when the grip was taken with no words selected, or once Esc cancelled the drag; either way the rest of the drag is ignored. */
  grabbedRef: RefObject<WordsSelection | null>;
  measure: () => Measured;
  captureReadingPosition: () => void;
  stops: readonly ScriptStop[];
  span: ScriptSpan | null;
  piecesByTurn: readonly ScriptPiece[][];
  layout: "desktop" | "phone";
  /** Grips may be drawn: the host takes selections, the words are up and no gesture is making one. */
  enabled: boolean;
  handleHint: CoachHint | undefined;
}) {
  const [places, setPlaces] = useState<HandlePlaces | null>(null);
  const [dragging, setDragging] = useState(false);

  const handlesShown = enabled && span !== null;
  // The grips can go while one is held (the selection is lost), and then no release comes.
  const gripsPresent = handlesShown && places !== null;
  useEffect(() => {
    if (!gripsPresent) {
      grabbedRef.current = null;
      setDragging(false);
    }
    return () => {
      grabbedRef.current = null;
    };
  }, [gripsPresent, grabbedRef]);
  const hintShown = handleHint?.shown ?? false;
  const releaseHint = handleHint?.onRelease;
  useEffect(() => {
    if (hintShown && span === null) releaseHint?.();
  }, [hintShown, span, releaseHint]);
  const startStop = span ? stopContaining(stops, span.start) : undefined;
  const endStop = span ? stopContaining(stops, span.end) : undefined;
  const startAt = startStop?.start;
  const endAt = endStop?.start;
  useLayoutEffect(() => {
    const next =
      handlesShown && startAt !== undefined && endAt !== undefined
        ? placeHandles(
            bodyRef.current,
            registryRef.current.get(startAt),
            registryRef.current.get(endAt),
          )
        : null;
    setPlaces((prev) => (samePlace(prev, next) ? prev : next));
  }, [
    handlesShown,
    startAt,
    endAt,
    piecesByTurn,
    layout,
    bodyRef,
    registryRef,
  ]);
  const replaceHandles = useCallback(() => {
    if (startAt === undefined || endAt === undefined) return;
    const next = placeHandles(
      bodyRef.current,
      registryRef.current.get(startAt),
      registryRef.current.get(endAt),
    );
    setPlaces((prev) => (samePlace(prev, next) ? prev : next));
  }, [startAt, endAt, bodyRef, registryRef]);
  useResizeObserver([bodyRef, headerInBody], replaceHandles, handlesShown);
  useEffect(() => {
    if (!handlesShown) return;
    document.fonts?.addEventListener("loadingdone", replaceHandles);
    return () =>
      document.fonts?.removeEventListener("loadingdone", replaceHandles);
  }, [handlesShown, replaceHandles]);

  useEffect(() => {
    if (!dragging) return;
    const cancel = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape" || grabbedRef.current === null) return;
      event.preventDefault();
      event.stopPropagation();
      liveRef.current.props.onSelect?.(grabbedRef.current);
      grabbedRef.current = null;
    };
    window.addEventListener("keydown", cancel, true);
    return () => window.removeEventListener("keydown", cancel, true);
  }, [dragging, grabbedRef, liveRef]);

  const dragHandle = (edge: HandleEdge, point: { x: number; y: number }) => {
    const now = liveRef.current;
    const body = bodyRef.current;
    if (!body || grabbedRef.current === null) return;
    const origin = body.getBoundingClientRect();
    const at = nearestStop(
      measure(),
      point.x - origin.left + body.scrollLeft,
      point.y - origin.top + body.scrollTop,
    );
    const targetStop = at === null ? undefined : now.stops[at];
    if (!targetStop) return;
    const next = dragEdge(now.stops, now.selection, edge, targetStop);
    if (next) now.props.onSelect?.(next);
  };

  const onGrab = () => {
    captureReadingPosition();
    const now = liveRef.current.selection;
    grabbedRef.current =
      now?.kind === "words"
        ? { kind: "words", anchor: now.anchor, head: now.head }
        : null;
    setDragging(true);
  };
  const onCancel = () => {
    if (grabbedRef.current === null) return;
    liveRef.current.props.onSelect?.(grabbedRef.current);
  };
  const onRelease = () => {
    grabbedRef.current = null;
    setDragging(false);
  };

  return {
    dragging,
    handlesShown,
    places,
    grips: { onDrag: dragHandle, onGrab, onCancel, onRelease },
  };
}

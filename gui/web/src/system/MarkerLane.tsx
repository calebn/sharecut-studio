import {
  type CSSProperties,
  type KeyboardEvent,
  type MouseEvent,
  memo,
  type PointerEvent,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { HANDLE_DRAG_MIN_PX, TOUCH_SLOP_PX } from "../hooks/gestureConstants";
import { useResizeObserver } from "../ui/useResizeObserver";
import { chapterTitle } from "../utils/chapterTitle";
import { isImeKey } from "../utils/imeKey";
import { clamp } from "../utils/math";
import { formatRulerTime, formatTime } from "../utils/time";
import { useStableCallback } from "../utils/useStableCallback";
import { Marker } from "./Marker";
import {
  buildGestureOrigin,
  buildPendingChapterFocus,
  computeDragPayload,
  edgeSliderValues,
  findPendingChapterReplacement,
  focusEdge,
  fraction,
  isMarkerMovable,
  isTrackBackground,
  isValidGestureOrigin,
  itemPresentation,
  markerGripValue,
  planNudgeStep,
  px,
  readRootFontPx,
  resolvePendingChapterFocus,
  sameItem,
  signed,
  updateStackButtons,
} from "./markerLaneHelpers";
import { StackChip } from "./markerLaneLeaves";
import {
  type ActiveNudge,
  type Dragged,
  type GestureOrigin,
  type ItemProps,
  type MarkerGrip,
  type MarkerLaneProps,
  type PendingChapterFocus,
  type Routes,
} from "./markerLaneTypes";
import {
  isRange,
  layoutMarkers,
  type StackButtonMetrics,
} from "./markerLayout";
import { ReadoutChip } from "./ReadoutChip";
import { round3, timeAtX } from "./rulerMath";
import { SystemIcon } from "./SystemIcon";
import { swallowsDuringDrag, useGrab } from "./useGrab";

export {
  type AddingChapter,
  MARKER_MIN_SPAN,
  type MarkerGrip,
  type MarkerLaneProps,
} from "./markerLaneTypes";
export type { LaneMarker } from "./markerLayout";

const isFinger = (event: PointerEvent<HTMLElement>) =>
  event.pointerType === "touch" || event.pointerType === "pen";

const MarkerItem = memo(function MarkerItem({
  placed,
  width,
  duration,
  selected,
  movable,
  dragging,
  hitProps,
  press,
  click,
  bodyKey,
  edgeKey,
  keyUp,
  blur,
  focus,
  hover,
  registerButton,
}: ItemProps) {
  const { marker } = placed;
  const id = marker.id;
  const { at, to, time, rootStyle } = itemPresentation(placed, width);
  const routes = (grip: MarkerGrip) => ({
    onPointerDown: (event: PointerEvent<HTMLElement>) => press(id, grip, event),
  });
  const buttonProps = {
    ...hitProps?.(id, "move"),
    ...(movable ? { "data-movable": "true" } : {}),
    onKeyDown: (event: KeyboardEvent<HTMLButtonElement>) => bodyKey(id, event),
    onKeyUp: keyUp,
    onFocus: () => focus(id),
    onBlur: (event: { relatedTarget: EventTarget | null }) =>
      blur(id, "move", event.relatedTarget),
    onPointerEnter: () => hover(id, true),
    onPointerLeave: () => hover(id, false),
    ...routes("move"),
  };
  const edge = (grip: "start" | "end") => {
    if (marker.kind !== "clip") return null;
    if (!(grip === "start" ? placed.startVisible : placed.endVisible)) {
      return null;
    }
    const { min, max, now } = edgeSliderValues(
      grip,
      marker.start,
      marker.end,
      duration,
    );
    return (
      <span
        key={grip}
        className="sys-marker-edge"
        data-edge={grip}
        data-dragging={dragging === grip || undefined}
        role="slider"
        tabIndex={-1}
        aria-label={`${grip === "start" ? "Start" : "End"} of ${marker.title}`}
        aria-orientation="horizontal"
        aria-valuemin={round3(min)}
        aria-valuemax={round3(max)}
        aria-valuenow={round3(now)}
        aria-valuetext={formatTime(now)}
        {...hitProps?.(id, grip)}
        onClick={(event) => click(id, event)}
        onKeyDown={(event) => edgeKey(id, grip, event)}
        onKeyUp={keyUp}
        onFocus={() => focus(id)}
        onBlur={(event) => blur(id, grip, event.relatedTarget)}
        onPointerEnter={() => hover(id, true)}
        onPointerLeave={() => hover(id, false)}
        {...routes(grip)}
      >
        <span className="sys-marker-grip" />
      </span>
    );
  };
  const buttonRef = useCallback(
    (element: HTMLButtonElement | null) => registerButton(id, element),
    [id, registerButton],
  );
  const shared = {
    at,
    selected,
    dragging: dragging !== null,
    stacked: placed.stacked,
    rootStyle,
    buttonProps,
    buttonRef,
    onSelect: (event: MouseEvent<HTMLButtonElement>) => click(id, event),
  };
  switch (marker.kind) {
    case "chapter":
      return (
        <Marker
          kind="chapter"
          title={marker.title}
          time={time}
          to={to}
          {...shared}
        />
      );
    case "comment":
      return (
        <Marker
          kind="comment"
          author={marker.author}
          time={time}
          to={isRange(marker) ? to : undefined}
          audioRemoved={marker.audioRemoved}
          {...shared}
        />
      );
    case "clip":
      return (
        <Marker
          kind="clip"
          title={marker.title}
          time={time}
          to={to}
          proposed={marker.proposed ?? false}
          {...shared}
        >
          {movable ? (
            <>
              {edge("start")}
              {edge("end")}
            </>
          ) : null}
        </Marker>
      );
  }
}, sameItem);

function AddField({
  at,
  leftPx,
  onCommit,
  onCancel,
}: {
  at: number;
  leftPx: string;
  onCommit: (seconds: number, title: string) => void;
  onCancel: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const done = useRef(false);
  const [title, setTitle] = useState("");
  const [empty, setEmpty] = useState(false);
  useEffect(() => input.current?.focus(), []);
  const finish = (commit: boolean) => {
    if (done.current) return;
    const name = chapterTitle(title);
    if (commit && name === "") {
      setEmpty(true);
      return;
    }
    done.current = true;
    if (commit) onCommit(at, name);
    else onCancel();
  };
  return (
    <span
      className="sys-marker-add"
      style={{ "--sys-marker-add-at": leftPx } as CSSProperties}
    >
      <SystemIcon name="flag" size={12} />
      <input
        ref={input}
        type="text"
        className="sys-marker-add-field"
        aria-label="Chapter name"
        aria-invalid={empty || undefined}
        value={title}
        onChange={(event) => {
          setTitle(event.target.value);
          setEmpty(false);
        }}
        onKeyDown={(event) => {
          if (isImeKey(event)) return;
          if (event.key !== "Escape" && event.key !== "Enter") return;
          event.preventDefault();
          event.stopPropagation();
          finish(event.key === "Enter");
        }}
        onBlur={() => finish(chapterTitle(title) !== "")}
      />
    </span>
  );
}

export const MarkerLane = memo(function MarkerLane({
  markers,
  authoritativeMarkers,
  start,
  pxPerSecond,
  width,
  duration,
  selected,
  readOnly = false,
  touch = false,
  label = "Markers",
  adding = null,
  anchorProps,
  hitProps,
  onSelect,
  onDragStart,
  onDrag,
  onDragEnd,
  onNudge,
  onNudgeEnd,
  onAdd,
  onAddCommit,
  onAddCancel,
  visibleRangePx = null,
}: MarkerLaneProps) {
  const root = useRef<HTMLDivElement>(null);
  const remProbe = useRef<HTMLSpanElement>(null);
  const track = useRef<HTMLDivElement>(null);
  const nudging = useRef<ActiveNudge | null>(null);
  const pendingChapterFocus = useRef<PendingChapterFocus | null>(null);
  const markerButtons = useRef(new Map<string, HTMLButtonElement>());
  const registerButton = useCallback(
    (id: string, element: HTMLButtonElement | null) => {
      if (element) markerButtons.current.set(id, element);
      else markerButtons.current.delete(id);
    },
    [],
  );
  const canceledKey = useRef(false);
  const windowedRef = useRef(visibleRangePx != null);
  useLayoutEffect(() => {
    windowedRef.current = visibleRangePx != null;
  }, [visibleRangePx]);
  const [held, setHeld] = useState<Dragged | null>(null);
  const [nudgedId, setNudgedId] = useState<string | null>(null);
  const [focusedId, setFocusedId] = useState<string | null>(null);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [openStackKey, setOpenStackKey] = useState<string | null>(null);
  const [pendingFocus, setPendingFocus] = useState<PendingChapterFocus | null>(
    null,
  );
  const [stackButtons, setStackButtons] = useState<
    ReadonlyMap<string, StackButtonMetrics>
  >(() => new Map());
  const measureButton = useStableCallback(
    (
      id: string,
      count: number,
      size: Omit<StackButtonMetrics, "count"> | null,
    ) => {
      setStackButtons((current) =>
        updateStackButtons(current, id, count, size),
      );
    },
  );

  const selectedIds = useMemo(() => new Set(selected ?? []), [selected]);
  const byId = useMemo(
    () => new Map(markers.map((marker) => [marker.id, marker])),
    [markers],
  );
  const sourceById = useMemo(
    () => new Map(authoritativeMarkers.map((marker) => [marker.id, marker])),
    [authoritativeMarkers],
  );
  const pendingFocusId = useMemo(() => {
    if (!pendingFocus) return null;
    if (sourceById.has(pendingFocus.prevId)) return pendingFocus.prevId;
    return (
      findPendingChapterReplacement(pendingFocus, sourceById, markers)?.id ??
      null
    );
  }, [pendingFocus, sourceById, markers]);
  const pinned = held?.id ?? nudgedId ?? undefined;
  const [rootFontPx, setRootFontPx] = useState(readRootFontPx);
  useResizeObserver(remProbe, () => {
    setRootFontPx(readRootFontPx());
  });
  const items = useMemo(
    () =>
      layoutMarkers(
        markers,
        start,
        pxPerSecond,
        width,
        pinned,
        stackButtons,
        rootFontPx,
      ),
    [markers, start, pxPerSecond, width, pinned, stackButtons, rootFontPx],
  );

  const left = () => root.current?.getBoundingClientRect().left ?? 0;
  const secondsAt = (clientX: number) =>
    clamp(timeAtX(clientX - left(), start, pxPerSecond), 0, duration);
  const movable = (id: string, grip: MarkerGrip = "move") =>
    isMarkerMovable(byId, id, readOnly, grip);
  const captureOrigin = (id: string, grip: MarkerGrip) =>
    buildGestureOrigin({
      id,
      grip,
      sourceById,
      byId,
      readOnly,
      duration,
      viewStart: start,
      pxPerSecond,
    });
  const validOrigin = (origin: GestureOrigin) =>
    isValidGestureOrigin(
      origin,
      sourceById,
      readOnly,
      start,
      pxPerSecond,
      duration,
    );

  const finishNudge = useStableCallback((committed: boolean) => {
    const now = nudging.current;
    nudging.current = null;
    if (!now) return;
    setNudgedId(null);
    const valid = committed && validOrigin(now.origin);
    if (!valid) {
      canceledKey.current = true;
    } else {
      const pending = buildPendingChapterFocus(
        now.origin,
        now.delta,
        sourceById,
        markerButtons.current,
      );
      if (pending) {
        pendingChapterFocus.current = pending;
        setPendingFocus(pending);
      }
    }
    onNudgeEnd?.(now.origin.id, now.origin.grip, valid);
  });
  const endNudge = useStableCallback(() => finishNudge(true));
  const grab = useGrab<GestureOrigin>({
    canGrab: (origin, event) =>
      validOrigin(origin) && (!isFinger(event) || selectedIds.has(origin.id)),
    slop: (_grip, event) =>
      isFinger(event) ? TOUCH_SLOP_PX : HANDLE_DRAG_MIN_PX,
    captureOnStart: () => track.current,
    onStart: (origin, pointer) => {
      const { id, grip } = origin;
      if (!validOrigin(origin) || onDragStart?.(id, grip, pointer) === false)
        return false;
      setHeld({
        id,
        grip,
        x: pointer.clientX - left(),
        from: grip === "end" ? origin.end : origin.start,
      });
      return true;
    },
    onMove: (origin, move) => {
      const { id, grip } = origin;
      const x = move.clientX - left();
      setHeld((now) => (now ? { ...now, x } : now));
      onDrag?.(
        id,
        grip,
        computeDragPayload(
          origin,
          move,
          duration,
          pxPerSecond,
          secondsAt(move.clientX),
        ),
      );
    },
    onEnd: ({ id, grip }, committed) => {
      setHeld(null);
      onDragEnd?.(id, grip, committed);
    },
  });
  useLayoutEffect(() => {
    const active = grab.active();
    if (active && !validOrigin(active)) grab.abort();
    if (nudging.current && !validOrigin(nudging.current.origin))
      finishNudge(false);
  });
  useLayoutEffect(() => {
    const pending = pendingChapterFocus.current;
    if (
      pending &&
      resolvePendingChapterFocus(
        pending,
        sourceById,
        markers,
        markerButtons.current,
        pendingFocus === pending,
      )
    ) {
      pendingChapterFocus.current = null;
      setPendingFocus(null);
    }
  }, [pendingFocus, sourceById, markers]);
  useEffect(() => () => finishNudge(false), [finishNudge]);

  const press = useStableCallback(
    (id: string, grip: MarkerGrip, event: PointerEvent<HTMLElement>) => {
      if (grab.active()) return;
      const origin = captureOrigin(id, grip);
      if (!origin) return;
      grab.press(origin, event);
      if (grab.active() === origin) finishNudge(false);
    },
  );
  const move = useStableCallback((event: PointerEvent<HTMLElement>) => {
    const active = grab.active();
    if (active && !validOrigin(active)) {
      grab.abort();
      return;
    }
    grab.move(event);
  });
  const up = useStableCallback((event: PointerEvent<HTMLElement>) => {
    const active = grab.active();
    if (active && !validOrigin(active)) {
      grab.abort();
      return;
    }
    grab.up(event);
  });
  const cancel = useStableCallback((event: PointerEvent<HTMLElement>) =>
    grab.cancel(event),
  );
  const blur = useStableCallback(
    (id: string, grip: MarkerGrip, relatedTarget?: EventTarget | null) => {
      const pointer = grab.active();
      if (pointer?.id === id && pointer.grip === grip) grab.abort();
      const nudge = nudging.current;
      if (nudge?.origin.id === id && nudge.origin.grip === grip) endNudge();
      if (
        windowedRef.current &&
        !(
          relatedTarget instanceof Node &&
          markerButtons.current
            .get(id)
            ?.closest(".sys-marker")
            ?.contains(relatedTarget)
        )
      ) {
        setFocusedId((current) => (current === id ? null : current));
      }
    },
  );
  const focus = useCallback((id: string) => {
    if (windowedRef.current) setFocusedId(id);
  }, []);
  const blurStack = useCallback(
    (stackKey: string, relatedTarget: EventTarget | null) => {
      if (!windowedRef.current) return;
      if (
        relatedTarget instanceof Element &&
        relatedTarget.closest('[data-kind="stack"]')
      ) {
        return;
      }
      setFocusedId((current) => (current === stackKey ? null : current));
    },
    [],
  );
  const hover = useCallback((id: string, entering: boolean) => {
    if (!windowedRef.current) return;
    if (entering) setHoveredId(id);
    else setHoveredId((current) => (current === id ? null : current));
  }, []);
  const openStack = useCallback((stackKey: string, open: boolean) => {
    if (open) setOpenStackKey(stackKey);
    else setOpenStackKey((current) => (current === stackKey ? null : current));
  }, []);
  const click = useStableCallback(
    (id: string, event: MouseEvent<HTMLElement>) => {
      if (grab.consumeClick(event)) return;
      onSelect(id, event.shiftKey || event.ctrlKey || event.metaKey);
    },
  );
  const select = useStableCallback((id: string) => onSelect(id, false));

  const arrowOf = (event: KeyboardEvent<HTMLElement>) =>
    event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
  const keys =
    (id: string, grip: MarkerGrip) => (event: KeyboardEvent<HTMLElement>) => {
      if (event.key === "Escape" && nudging.current) {
        event.preventDefault();
        event.stopPropagation();
        finishNudge(false);
        return;
      }
      const direction = arrowOf(event);
      if (grab.dragging() && swallowsDuringDrag(event)) {
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      if (direction === 0 || event.ctrlKey || event.metaKey) return;
      const marker = byId.get(id);
      if (!marker || !movable(id, grip)) return;
      if (grip === "move" && !selectedIds.has(id)) return;
      if (event.altKey) {
        if (marker.kind !== "clip") return;
        event.preventDefault();
        event.stopPropagation();
        focusEdge(event.currentTarget, grip, direction);
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      const step = planNudgeStep({
        current: nudging.current,
        id,
        grip,
        direction,
        big: event.shiftKey,
        repeat: event.repeat,
        canceledKey: canceledKey.current,
        duration,
        validOrigin,
        captureOrigin,
      });
      if (step.status === "skip") return;
      if (step.status === "abort") {
        finishNudge(false);
        return;
      }
      canceledKey.current = false;
      if (step.clearPendingFocus) {
        pendingChapterFocus.current = null;
        setPendingFocus(null);
      }
      nudging.current = step.next;
      setNudgedId(id);
      onNudge?.(id, grip, step.stepDelta, { repeat: event.repeat });
    };
  const bodyKey = useStableCallback(
    (id: string, event: KeyboardEvent<HTMLElement>) => keys(id, "move")(event),
  );
  const edgeKey = useStableCallback(
    (id: string, grip: MarkerGrip, event: KeyboardEvent<HTMLElement>) =>
      keys(id, grip)(event),
  );
  const keyUp = useStableCallback((event: KeyboardEvent<HTMLElement>) => {
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      canceledKey.current = false;
      if (nudging.current) {
        event.stopPropagation();
        endNudge();
      }
    }
  });

  const routes: Routes = {
    press,
    click,
    bodyKey,
    edgeKey,
    keyUp,
    blur,
    focus,
    hover,
    registerButton,
  };

  const visibleItems = useMemo(() => {
    if (!visibleRangePx) return items;
    const { startPx, endPx } = visibleRangePx;
    return items.filter((item) => {
      if (
        item.right + item.reachEnd >= startPx &&
        item.left - item.reachStart <= endPx
      ) {
        return true;
      }
      if (item.type === "stack") {
        const stackKey = `stack:${item.hidden[0]?.id ?? ""}`;
        return (
          stackKey === focusedId ||
          stackKey === hoveredId ||
          stackKey === openStackKey ||
          item.hidden.some(
            (marker) =>
              selectedIds.has(marker.id) ||
              marker.id === held?.id ||
              marker.id === nudgedId ||
              marker.id === pendingFocusId ||
              marker.id === focusedId ||
              marker.id === hoveredId,
          )
        );
      }
      const id = item.marker.id;
      return (
        selectedIds.has(id) ||
        id === held?.id ||
        id === nudgedId ||
        id === pendingFocusId ||
        id === focusedId ||
        id === hoveredId
      );
    });
  }, [
    items,
    visibleRangePx,
    selectedIds,
    held?.id,
    nudgedId,
    pendingFocusId,
    focusedId,
    hoveredId,
    openStackKey,
  ]);

  const addAt = adding ? (adding.at - start) * pxPerSecond : 0;
  const heldMarker = held ? byId.get(held.id) : undefined;
  const heldValue = held ? markerGripValue(byId, held.id, held.grip) : 0;

  return (
    <div
      ref={root}
      className="sys-markers"
      role="group"
      aria-label={label}
      {...anchorProps}
      data-readonly={readOnly || undefined}
      data-touch={touch || undefined}
      style={{ "--sys-markers-width": px(width) } as CSSProperties}
    >
      <div
        ref={track}
        className="sys-markers-track"
        onPointerMove={move}
        onPointerUp={up}
        onPointerCancel={cancel}
        onLostPointerCapture={(event) => {
          if (event.target === event.currentTarget) cancel(event);
        }}
        onDoubleClick={(event) => {
          if (readOnly || !onAdd || !isTrackBackground(event.target)) return;
          onAdd(secondsAt(event.clientX));
        }}
      >
        {visibleItems.map((item) =>
          item.type === "stack" ? (
            <StackChip
              key={`stack-${item.hidden[0]?.id}`}
              placed={item}
              leftFraction={fraction(item.left, width)}
              reachInline={`${px(-item.reachStart)} ${px(-item.reachEnd)}`}
              selected={item.hidden.some((marker) =>
                selectedIds.has(marker.id),
              )}
              select={select}
              measureButton={measureButton}
              onFocusStack={focus}
              onBlurStack={blurStack}
              onHoverStack={hover}
              onOpenStack={openStack}
            />
          ) : (
            <MarkerItem
              key={item.marker.id}
              placed={item}
              width={width}
              duration={duration}
              selected={selectedIds.has(item.marker.id)}
              movable={movable(item.marker.id)}
              dragging={held?.id === item.marker.id ? held.grip : null}
              hitProps={hitProps}
              {...routes}
            />
          ),
        )}
        {adding && onAddCommit && onAddCancel ? (
          <AddField
            key={adding.at}
            at={adding.at}
            leftPx={px(addAt)}
            onCommit={onAddCommit}
            onCancel={onAddCancel}
          />
        ) : null}
      </div>
      <span ref={remProbe} className="sys-markers-rem" aria-hidden="true" />
      {held && heldMarker ? (
        <ReadoutChip
          delta={signed(heldValue - held.from)}
          value={formatRulerTime(heldValue, 0.01)}
          at={{ x: held.x, y: 0 }}
        />
      ) : null}
    </div>
  );
});

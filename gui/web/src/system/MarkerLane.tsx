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
import { clamp } from "../utils/math";
import { formatRulerTime, formatTime } from "../utils/time";
import { useStableCallback } from "../utils/useStableCallback";
import { boundedDelta, spanBounds, within } from "./dragBounds";
import { Marker, type MarkerAttrs } from "./Marker";
import { StackChip } from "./markerLaneLeaves";
import {
  isRange,
  type LaneMarker,
  layoutMarkers,
  markerEnd,
  type PlacedMarker,
  type StackButtonMetrics,
} from "./markerLayout";
import { ReadoutChip } from "./ReadoutChip";
import { round3, timeAtX } from "./rulerMath";
import { SystemIcon } from "./SystemIcon";
import {
  type GrabMove,
  type GrabPointer,
  swallowsDuringDrag,
  useGrab,
} from "./useGrab";

export type { LaneMarker } from "./markerLayout";

function readRootFontPx(): number {
  return (
    Number.parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
  );
}

export type MarkerGrip = "move" | "start" | "end";

type MarkerDrag = GrabMove & {
  /** Seconds moved since the press. */
  delta: number;
  /** The time under the pointer, held to the episode. */
  seconds: number;
};

type MarkerNudge = { repeat: boolean };

export type AddingChapter = { at: number };

export type MarkerLaneProps = {
  /** Keep the array and its objects stable between renders. */
  markers: readonly LaneMarker[];
  /** Unpreviewed markers from host truth; guards drags and nudges against concurrent updates. */
  authoritativeMarkers: readonly LaneMarker[];
  start: number;
  pxPerSecond: number;
  /** In px. The same `start`, `pxPerSecond` and `width` as the ruler. */
  width: number;
  duration: number;
  selected?: readonly string[];
  /** A guest selects markers and reads their tips but cannot move or add them. */
  readOnly?: boolean;
  /** 44 px edge and hit areas; a coarse pointer does this by itself. */
  touch?: boolean;
  label?: string;
  /** Shows the inline name field of a chapter just added at this time. */
  adding?: AddingChapter | null;
  anchorProps?: MarkerAttrs;
  /** Attributes for a marker's button (`move`) and for a bracket's edges, such as `data-hit-*`. Keep it stable. The `+N` stack chip carries none: it opens its overflow menu natively. */
  hitProps?: (id: string, grip: MarkerGrip) => MarkerAttrs | undefined;
  /** `additive` is Shift, Ctrl or Cmd. */
  onSelect: (id: string, additive: boolean) => void;
  /** First movement of a drag, never a tap. Return `false` to refuse it. */
  onDragStart?: (
    id: string,
    grip: MarkerGrip,
    pointer: GrabPointer,
  ) => boolean | undefined;
  onDrag?: (id: string, grip: MarkerGrip, drag: MarkerDrag) => void;
  /** `committed` is false when Escape, a blur, the browser, a lost capture or unmounting ended it. */
  onDragEnd?: (id: string, grip: MarkerGrip, committed: boolean) => void;
  /** 0.1 s per press, Shift 1 s; a held key calls again with `repeat` set. */
  onNudge?: (
    id: string,
    grip: MarkerGrip,
    seconds: number,
    nudge: MarkerNudge,
  ) => void;
  /** Called when a keyboard nudge ends; `committed` is false when Escape, a blur, a pointer grab, or an outside change cancels it. */
  onNudgeEnd?: (id: string, grip: MarkerGrip, committed: boolean) => void;
  /** A double-click on empty lane. The host then passes `adding`. */
  onAdd?: (seconds: number) => void;
  onAddCommit?: (seconds: number, title: string) => void;
  /** Escape in the name field, or leaving it empty. */
  onAddCancel?: () => void;
};

export const MARKER_MIN_SPAN = 0.1;
const NUDGE = 0.1;
const NUDGE_BIG = 1;

type Held = { id: string; grip: MarkerGrip };
type Dragged = Held & { x: number; from: number };
type GestureOrigin = Held & {
  kind: "chapter" | "clip";
  start: number;
  end: number;
  duration: number;
  viewStart: number;
  pxPerSecond: number;
};

const px = (value: number) => `${Math.round(value * 100) / 100}px`;
const fraction = (value: number, width: number) => value / Math.max(width, 1);

function timeText(marker: LaneMarker): string {
  const from = formatRulerTime(marker.start, 0.1);
  return isRange(marker)
    ? `${from} to ${formatRulerTime(markerEnd(marker), 0.1)}`
    : from;
}

function signed(seconds: number): string {
  const sign = seconds < 0 ? "−" : "+";
  return `${sign}${Math.abs(seconds).toFixed(2)} s`;
}

const isFinger = (event: PointerEvent<HTMLElement>) =>
  event.pointerType === "touch" || event.pointerType === "pen";

type Routes = {
  press: (
    id: string,
    grip: MarkerGrip,
    event: PointerEvent<HTMLElement>,
  ) => void;
  click: (id: string, event: MouseEvent<HTMLElement>) => void;
  bodyKey: (id: string, event: KeyboardEvent<HTMLElement>) => void;
  edgeKey: (
    id: string,
    grip: MarkerGrip,
    event: KeyboardEvent<HTMLElement>,
  ) => void;
  keyUp: (event: KeyboardEvent<HTMLElement>) => void;
  blur: (id: string, grip: MarkerGrip) => void;
  registerButton: (id: string, element: HTMLButtonElement | null) => void;
};

type ItemProps = Routes & {
  placed: PlacedMarker;
  width: number;
  duration: number;
  selected: boolean;
  movable: boolean;
  dragging: MarkerGrip | null;
  hitProps: MarkerLaneProps["hitProps"];
};

function samePlaced(a: PlacedMarker, b: PlacedMarker): boolean {
  return (
    a.marker === b.marker &&
    a.left === b.left &&
    a.right === b.right &&
    a.titleEnd === b.titleEnd &&
    a.startVisible === b.startVisible &&
    a.endVisible === b.endVisible &&
    a.stacked === b.stacked &&
    a.reachStart === b.reachStart &&
    a.reachEnd === b.reachEnd
  );
}

/** The layout hands out a fresh `placed` each time, so it is compared by what it holds. */
function sameItem(a: ItemProps, b: ItemProps): boolean {
  const { placed: placedA, ...restA } = a;
  const { placed: placedB, ...restB } = b;
  return (
    samePlaced(placedA, placedB) &&
    (Object.keys(restA) as (keyof typeof restA)[]).every((key) =>
      Object.is(restA[key], restB[key]),
    )
  );
}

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
  registerButton,
}: ItemProps) {
  const { marker } = placed;
  const id = marker.id;
  const at = fraction(placed.left, width);
  const to = fraction(
    marker.kind === "chapter" ? placed.titleEnd : placed.right,
    width,
  );
  const time = timeText(marker);
  const rootStyle = {
    "--sys-marker-reach-inline": `${px(-placed.reachStart)} ${px(-placed.reachEnd)}`,
  } as CSSProperties;
  const routes = (grip: MarkerGrip) => ({
    onPointerDown: (event: PointerEvent<HTMLElement>) => press(id, grip, event),
  });
  const buttonProps = {
    ...hitProps?.(id, "move"),
    ...(movable ? { "data-movable": "true" } : {}),
    onKeyDown: (event: KeyboardEvent<HTMLButtonElement>) => bodyKey(id, event),
    onKeyUp: keyUp,
    onBlur: () => blur(id, "move"),
    ...routes("move"),
  };
  const edge = (grip: "start" | "end") => {
    if (marker.kind !== "clip") return null;
    if (!(grip === "start" ? placed.startVisible : placed.endVisible)) {
      return null;
    }
    const bounds = spanBounds(
      grip,
      marker.start,
      marker.end,
      duration,
      MARKER_MIN_SPAN,
    );
    const [min, max] = bounds;
    const now = within(bounds, grip === "start" ? marker.start : marker.end);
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
        onBlur={() => blur(id, grip)}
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
          if (event.key !== "Escape" && event.key !== "Enter") return;
          if (event.key === "Enter" && event.nativeEvent.isComposing) return;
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
}: MarkerLaneProps) {
  const root = useRef<HTMLDivElement>(null);
  const remProbe = useRef<HTMLSpanElement>(null);
  const track = useRef<HTMLDivElement>(null);
  const nudging = useRef<{ origin: GestureOrigin; delta: number } | null>(null);
  const pendingChapterFocus = useRef<{
    prevId: string;
    title: string;
    targetStart: number;
    sourceButton: HTMLButtonElement;
  } | null>(null);
  const markerButtons = useRef(new Map<string, HTMLButtonElement>());
  const registerButton = useCallback(
    (id: string, element: HTMLButtonElement | null) => {
      if (element) markerButtons.current.set(id, element);
      else markerButtons.current.delete(id);
    },
    [],
  );
  const canceledKey = useRef(false);
  const [held, setHeld] = useState<Dragged | null>(null);
  const [nudgedId, setNudgedId] = useState<string | null>(null);
  const [stackButtons, setStackButtons] = useState<
    ReadonlyMap<string, StackButtonMetrics>
  >(() => new Map());
  const measureButton = useStableCallback(
    (
      id: string,
      count: number,
      size: Omit<StackButtonMetrics, "count"> | null,
    ) => {
      setStackButtons((current) => {
        const previous = current.get(id);
        if (size === null) {
          if (previous?.count !== count) return current;
          const next = new Map(current);
          next.delete(id);
          return next;
        }
        if (
          previous?.count === count &&
          previous.width === size.width &&
          previous.borderStart === size.borderStart &&
          previous.borderEnd === size.borderEnd
        ) {
          return current;
        }
        const next = new Map(current);
        next.set(id, { count, ...size });
        return next;
      });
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
  const movable = (id: string, grip: MarkerGrip = "move") => {
    const marker = byId.get(id);
    if (!marker || readOnly || marker.kind === "comment") return false;
    return grip === "move" || marker.kind === "clip";
  };
  const valueOf = (id: string, grip: MarkerGrip) => {
    const marker = byId.get(id);
    if (!marker) return 0;
    return grip === "end" ? markerEnd(marker) : marker.start;
  };

  const captureOrigin = (
    id: string,
    grip: MarkerGrip,
  ): GestureOrigin | null => {
    const source = sourceById.get(id);
    if (!source || source.kind === "comment" || !movable(id, grip)) return null;
    return {
      id,
      grip,
      kind: source.kind,
      start: source.start,
      end: markerEnd(source),
      duration,
      viewStart: start,
      pxPerSecond,
    };
  };
  const validOrigin = (origin: GestureOrigin) => {
    const source = sourceById.get(origin.id);
    return (
      !readOnly &&
      source?.kind === origin.kind &&
      source.start === origin.start &&
      markerEnd(source) === origin.end &&
      duration === origin.duration &&
      start === origin.viewStart &&
      pxPerSecond === origin.pxPerSecond
    );
  };
  const finishNudge = useStableCallback((committed: boolean) => {
    const now = nudging.current;
    nudging.current = null;
    if (!now) return;
    setNudgedId(null);
    const valid = committed && validOrigin(now.origin);
    if (!valid) {
      canceledKey.current = true;
    } else if (now.origin.kind === "chapter" && now.delta !== 0) {
      const active = document.activeElement;
      const source = sourceById.get(now.origin.id);
      if (
        source?.kind === "chapter" &&
        active instanceof HTMLButtonElement &&
        markerButtons.current.get(now.origin.id) === active
      ) {
        pendingChapterFocus.current = {
          prevId: now.origin.id,
          title: source.title,
          targetStart: now.origin.start + now.delta,
          sourceButton: active,
        };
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
      onDrag?.(id, grip, {
        ...move,
        delta: boundedDelta(
          spanBounds(
            grip,
            origin.start,
            origin.end,
            origin.duration,
            MARKER_MIN_SPAN,
          ),
          grip === "end" ? origin.end : origin.start,
          move.dx / origin.pxPerSecond,
        ),
        seconds: secondsAt(move.clientX),
      });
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
    const pending = pendingChapterFocus.current;
    if (pending) {
      const focused = document.activeElement;
      if (
        focused &&
        focused !== document.body &&
        focused !== pending.sourceButton
      ) {
        pendingChapterFocus.current = null;
      } else if (!sourceById.has(pending.prevId)) {
        const replacement = markers
          .filter((m) => m.kind === "chapter" && m.title === pending.title)
          .sort(
            (a, b) =>
              Math.abs(a.start - pending.targetStart) -
              Math.abs(b.start - pending.targetStart),
          )[0];
        const button = replacement
          ? markerButtons.current.get(replacement.id)
          : undefined;
        button?.focus({ preventScroll: true });
        pendingChapterFocus.current = null;
      }
    }
  });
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
  const blur = useStableCallback((id: string, grip: MarkerGrip) => {
    const pointer = grab.active();
    if (pointer?.id === id && pointer.grip === grip) grab.abort();
    const nudge = nudging.current;
    if (nudge?.origin.id === id && nudge.origin.grip === grip) endNudge();
  });
  const click = useStableCallback(
    (id: string, event: MouseEvent<HTMLElement>) => {
      if (grab.consumeClick(event)) return;
      onSelect(id, event.shiftKey || event.ctrlKey || event.metaKey);
    },
  );
  const select = useStableCallback((id: string) => onSelect(id, false));

  const focusEdge = (
    from: HTMLElement,
    grip: MarkerGrip,
    direction: -1 | 1,
  ) => {
    const order: readonly MarkerGrip[] = ["move", "start", "end"];
    const next = order[order.indexOf(grip) + direction];
    if (!next) return;
    from
      .closest(".sys-marker")
      ?.querySelector<HTMLElement>(
        next === "move" ? ".sys-marker-hit" : `[data-edge="${next}"]`,
      )
      ?.focus();
  };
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
      if (event.repeat && canceledKey.current && !nudging.current) return;
      const current = nudging.current;
      if (
        current &&
        (!validOrigin(current.origin) ||
          current.origin.id !== id ||
          current.origin.grip !== grip)
      ) {
        finishNudge(false);
        return;
      }
      const origin = current?.origin ?? captureOrigin(id, grip);
      if (!origin) return;
      canceledKey.current = false;
      const previous = current?.delta ?? 0;
      const delta = boundedDelta(
        spanBounds(
          grip,
          origin.start,
          origin.end,
          origin.duration,
          MARKER_MIN_SPAN,
        ),
        grip === "end" ? origin.end : origin.start,
        previous + direction * (event.shiftKey ? NUDGE_BIG : NUDGE),
      );
      if (!current) pendingChapterFocus.current = null;
      nudging.current = { origin, delta };
      setNudgedId(id);
      onNudge?.(id, grip, delta - previous, { repeat: event.repeat });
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
    registerButton,
  };

  const addAt = adding ? (adding.at - start) * pxPerSecond : 0;
  const heldMarker = held ? byId.get(held.id) : undefined;
  const heldValue = held ? valueOf(held.id, held.grip) : 0;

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
          if (readOnly || !onAdd) return;
          if (
            event.target instanceof Element &&
            event.target.closest(".sys-marker, .sys-marker-add")
          ) {
            return;
          }
          onAdd(secondsAt(event.clientX));
        }}
      >
        {items.map((item) =>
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

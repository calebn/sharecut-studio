import type { KeyboardEvent, MouseEvent, PointerEvent } from "react";
import type { MarkerAttrs } from "./Marker";
import type { LaneMarker, PlacedMarker } from "./markerLayout";
import type { GrabMove, GrabPointer } from "./useGrab";

export type MarkerGrip = "move" | "start" | "end";

export type MarkerDrag = GrabMove & {
  /** Seconds moved since the press. */
  delta: number;
  /** The time under the pointer, held to the episode. */
  seconds: number;
};

export type MarkerNudge = { repeat: boolean };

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
  /** Optional viewport window in lane px; mounts only items intersecting it (plus selected, focused, hovered, or active items) while preserving full-list layoutMarkers grouping. */
  visibleRangePx?: { startPx: number; endPx: number } | null;
  /** Escape in the name field, or leaving it empty. */
  onAddCancel?: () => void;
};

export const MARKER_MIN_SPAN = 0.1;
export const NUDGE = 0.1;
export const NUDGE_BIG = 1;

export type Held = { id: string; grip: MarkerGrip };
export type Dragged = Held & { x: number; from: number };
export type GestureOrigin = Held & {
  kind: "chapter" | "clip";
  start: number;
  end: number;
  duration: number;
  viewStart: number;
  pxPerSecond: number;
};

export type ActiveNudge = { origin: GestureOrigin; delta: number };

export type PendingChapterFocus = {
  prevId: string;
  title: string;
  targetStart: number;
  sourceButton: HTMLButtonElement;
};

export type Routes = {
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
  blur: (
    id: string,
    grip: MarkerGrip,
    relatedTarget?: EventTarget | null,
  ) => void;
  focus: (id: string) => void;
  hover: (id: string, entering: boolean) => void;
  registerButton: (id: string, element: HTMLButtonElement | null) => void;
};

export type ItemProps = Routes & {
  placed: PlacedMarker;
  width: number;
  duration: number;
  selected: boolean;
  movable: boolean;
  dragging: MarkerGrip | null;
  hitProps: MarkerLaneProps["hitProps"];
};

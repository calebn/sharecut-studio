import type { SoftBoundary } from "../edit/nudgeBoundaries";
import type { ChipFinger } from "./chipGesture";
import type { DetentTrack } from "./dragDetent";
import type { HitPoint } from "./hitCandidates";
import type { ResolvedHit } from "./hitTargets";
import type { DragAxis, HitKind } from "./inputContract";

/** What the chooser shows; the router owns it and the view renders it. */
export interface ChooserView {
  origin: HitPoint;
  hits: readonly ResolvedHit[];
  /** The opening finger is still down: lifting on a chip picks it. */
  fingerDown: boolean;
  /** The chip under that finger: a hit index, or none. */
  over: number | null;
  /** The chip under the finger is armed: a slide along its axis drags it. */
  armed: boolean;
}

/** A target the router handed a press to, for the inspector to name. */
export interface RoutedTarget {
  kind: HitKind;
  id: string;
}

/** What the create menu shows; the router owns it and the view renders it. */
export interface CreateView {
  /** Where the long-press landed, viewport px. */
  origin: HitPoint;
  /** The surface under it: a lane, the envelope layer, a pending region. */
  surface: Element;
  /** The opening finger is still down: lifting on an item picks it. */
  fingerDown: boolean;
  /** The item under that finger, by index. */
  over: number | null;
}

/** An armed target, for the timeline to name and announce. */
export interface ArmedTarget extends RoutedTarget {
  axis: DragAxis;
  quiet?: boolean;
}

/** A soft boundary holding an armed drag, at viewport x. */
export interface DetentView {
  x: number;
  boundary: SoftBoundary;
}

export interface HitRoutingOptions {
  /** A settled touch tap where holding would have opened the chooser. */
  onAmbiguousTap?: (element: Element, origin: HitPoint) => void;
  onPreHold?: (origin: HitPoint | null) => void;
  onChooser?: (view: ChooserView | null) => void;
  onCreate?: (view: CreateView | null) => void;
  /** A target was armed (`null`: the armed drag ended or was cancelled). */
  onArm?: (armed: ArmedTarget | null) => void;
  /**
   * The soft boundaries, in timeline seconds, an armed `target` (at `sec`)
   * detents at; none when absent.
   */
  detents?: (target: RoutedTarget, sec: number) => readonly SoftBoundary[];
  /** The timeline's zoom, to place those boundaries. */
  pxPerSec?: () => number;
  /** An armed drag reached a soft boundary (`null`: it left it, or ended). */
  onDetent?: (detent: DetentView | null) => void;
  /**
   * A press went to a target (`null`: to a surface such as a clip body): a
   * tap, a chip pick, an arm, or a press on a target that takes it at once.
   */
  onTarget?: (target: RoutedTarget | null) => void;
  /**
   * Called as the first pointer lands, before any target sees it; the
   * returned function puts back what that press changed (the selection) when
   * a second finger turns the gesture into a pinch or pan.
   */
  snapshot?: () => () => void;
  /**
   * Auto precision on the phone shell (#1184): `arm` may take an armed target's
   * drag; the arming finger's moves and lift go to it until commit or cancel.
   */
  precision?: PrecisionHandoff;
}

export interface PrecisionHandoff {
  arm: (element: Element, down: PointerEvent) => boolean;
  move: (event: PointerEvent) => void;
  up: (event: PointerEvent) => void;
  cancel: () => void;
}

export interface HitRouter {
  dispose: () => void;
  /** True when the press layer owns `down`, a touch the router deferred. */
  defers: (down: PointerEvent) => boolean;
  claimsClick: (event: Event) => boolean;
  /**
   * The press layer saw a long press: open the chooser, arm or select the
   * one target, or open the create menu.
   */
  longPress: () => void;
  /** Cancels the routed touch when its press is interrupted. */
  cancelPress: (down: PointerEvent) => void;
  /**
   * Commits chip `index`: a tap replay for a pointer pick, or the target's
   * own activation for a keyboard or assistive-technology pick (`null`).
   */
  choose: (index: number, pointerType: string | null) => void;
  /**
   * Opens the create menu at `origin` on `surface` with no finger down: the
   * right-click and keyboard twin of a long press on empty space (#1793).
   */
  openCreate: (origin: HitPoint, surface: Element) => boolean;
  /** Closes the chooser or the create menu with no change. */
  close: () => void;
  /** Drops the armed drag on `element`, whose owner already cancelled it. */
  disarm: (element: Element) => void;
}

export type PressingPhase = {
  kind: "pressing";
  down: PointerEvent;
  origin: HitPoint;
  at: HitPoint;
  hits: ResolvedHit[];
  stopPreHold: (() => void) | null;
  scrolling: boolean;
  winner: Element;
  /** Where a tap goes: the winner, or a mark a finger's tap reaches. */
  tap: Element;
};

export type OpenPhase = {
  kind: "open";
  view: ChooserView;
  pointerId: number;
  /** The finger that is down, if any, against the chips. */
  finger: ChipFinger;
  /** The settle timer for `finger`. */
  timers: ReturnType<typeof setTimeout>[];
};

export type CreatePhase = {
  kind: "create";
  view: CreateView;
  pointerId: number;
};

export type GrabbedPhase = {
  /** An armed target: the finger drives it along its axes. */
  kind: "grabbed";
  pointerId: number;
  element: Element;
  offset: HitPoint;
  origin: HitPoint;
  moved: boolean;
  axis: DragAxis;
  /** Where the target was armed; an `x` drag keeps this y. */
  from: HitPoint;
  /** Where it last went. */
  at: HitPoint;
  detents: DetentTrack | null;
};

export type Phase =
  | { kind: "idle" }
  | {
      kind: "routed";
      pointerId: number;
      element: Element;
      origin: HitPoint;
      moved: boolean;
      touch: boolean;
    }
  | PressingPhase
  | OpenPhase
  | CreatePhase
  | GrabbedPhase
  | {
      kind: "precision";
      pointerId: number;
    };

export const IDLE: Phase = { kind: "idle" };

/** Every finger (touch pointer) down on the timeline, and whether two or more met there. */
export interface MultiTouch {
  /** By pointer id, the press each began with. */
  pointers: Map<number, PointerEvent>;
  /** A second finger landed: pinch or pan owns them all until all lift. */
  multi: boolean;
  /** Puts back what the first press changed (`HitRoutingOptions.snapshot`). */
  restore: (() => void) | null;
}

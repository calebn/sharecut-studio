import { createContext, type KeyboardEvent } from "react";
import type {
  FixTextVia,
  ScriptGesture,
  ScriptGestureEnd,
} from "./scriptGesture";
import type {
  FindHit,
  ScriptSelection,
  ScriptSpan,
  ScriptStop,
  ScriptTurn,
  WordsSelection,
} from "./scriptPieces";
import type { MarginControl, StopRects } from "./scriptSelection";

/** What the pane tells its host. Every one is optional. */
export type ScriptCallbacks = {
  /**
   * Rolls a cut's seam from its pill: drag either edge, or Alt with an arrow
   * key. `canRoll` says whether the pill draws them; `limits` is asked when a
   * drag or key starts and is null when the roll must wait. `id` is the cut's
   * id. A new object re-renders every pill, so keep it between renders.
   */
  seamRoll?: {
    canRoll: (id: string) => boolean;
    limits: (id: string) => { minMs: number; maxMs: number } | null;
    commit: (id: string, deltaMs: number) => void;
  };
  /** The caret moved: a click, or a plain arrow, Home or End. It sits before word `before`. */
  onCaret?: (before: number, from: "tap" | "key") => void;
  /**
   * The selection changed and is settled: a click, Shift with a key or a click,
   * a grip, or a drag or long press let go. The one callback a host writes the
   * store from. A drag cancelled by Esc calls nothing here.
   */
  onSelect?: (selection: WordsSelection) => void;
  /**
   * A mouse or pen drag has moved past its slop, or a touch has held for the
   * long-press time, from word `anchor` (a window index). Return `false` to
   * refuse it. The pane draws the selection itself while the gesture runs and
   * the `selection` prop stays as it was, so a refused or cancelled gesture
   * needs no undoing.
   */
  onSelectionStart?: (
    anchor: number,
    gesture: ScriptGesture,
  ) => boolean | undefined;
  /** The head moved to another place: a preview, never a store write. */
  onSelectionChange?: (
    anchor: number,
    head: number,
    gesture: ScriptGesture,
  ) => void;
  /**
   * The gesture is over. `committed` is false when Esc, a lost or cancelled
   * pointer, a second finger, a blur or unmounting ended it; true on release,
   * and `onSelect` follows with the same selection.
   */
  onSelectionEnd?: (
    anchor: number,
    head: number,
    gesture: ScriptGestureEnd,
  ) => void;
  /**
   * Fix text was asked for on `span`: Enter or F2 on a selected word, or a
   * double-tap on a word. Typing never asks. Without this
   * callback Enter on a selected word runs `onPrimary` and F2 reaches the
   * keymap.
   */
  onFixText?: (span: ScriptSpan, via: FixTextVia) => void;
  /** The playhead should go to this word. */
  onSeek?: (index: number) => void;
  /** Enter on a word inside the selection: the selection's main verb. */
  onPrimary?: () => void;
  /** Esc with something selected. */
  onClearSelection?: () => void;
  onDeleteBefore?: (before: number) => boolean;
  /** Escape on an unselected seam, before its tooltip dismisses. */
  onUnselectedSeamEscape?: () => void;
  onSeamSelect?: (id: string) => void;
  onSuggestionSelect?: (id: string) => void;
  /** The turn's time was pressed. */
  onSeekTurn?: (turnId: string) => void;
  /** The speaker's name was pressed. The popover anchors to `anchor`. */
  onSpeaker?: (turnId: string, anchor: HTMLElement) => void;
  onFind?: () => void;
  onFindTargetChange?: (target: HTMLButtonElement | null) => void;
  /** Jump to the next word the transcript is unsure of. */
  onNextUnsure?: () => void;
  /** Jump back to the previous unsure word (Alt+Up on a word; Alt+Down goes to the next). */
  onPreviousUnsure?: () => void;
  onShowCutTextChange?: (show: boolean) => void;
  onFollowChange?: (follow: boolean) => void;
  onBackToPlayhead?: () => void;
  /** The reader scrolled by hand: wheel, touch, scrollbar or paging key. The host turns follow off. */
  onUserScroll?: () => void;
};

export const SeamRollContext =
  createContext<ScriptCallbacks["seamRoll"]>(undefined);

export type FoundHit = FindHit & { current: boolean };

/** A turn's margin controls in reading order, the stop its words begin at and the stop before it. */
export type TurnMargin = {
  controls: readonly MarginControl[];
  first: number;
  before: number | undefined;
};

/** The pane's latest render, for handlers that keep one identity. */
export type ScriptLive = {
  stops: readonly ScriptStop[];
  stopPos: ReadonlyMap<number, number>;
  margin: ReadonlyMap<string, TurnMargin>;
  marginAt: ReadonlyMap<number, string>;
  selection: ScriptSelection | null;
  ownCaret: number | undefined;
  turns: readonly ScriptTurn[];
  showCutText: boolean;
  props: Pick<
    ScriptCallbacks,
    | "onCaret"
    | "onSelect"
    | "onSelectionStart"
    | "onSelectionChange"
    | "onSelectionEnd"
    | "onFixText"
    | "onUserScroll"
    | "onSeek"
    | "onPrimary"
    | "onClearSelection"
    | "onDeleteBefore"
    | "onUnselectedSeamEscape"
    | "onSeamSelect"
    | "onSuggestionSelect"
    | "onSeekTurn"
    | "onSpeaker"
    | "onNextUnsure"
    | "onPreviousUnsure"
  >;
};

/** Handlers with one identity for the pane's life, so a playhead tick leaves every memoized piece alone. */
export type ScriptActions = {
  register: (start: number, el: HTMLElement | null) => void;
  registerMargin: (
    turnId: string,
    control: MarginControl,
    el: HTMLElement | null,
  ) => void;
  marginKey: (
    event: KeyboardEvent<HTMLElement>,
    turnId: string,
    control: MarginControl,
  ) => void;
  click: (index: number, event: { shiftKey: boolean; detail: number }) => void;
  key: (event: KeyboardEvent<HTMLElement>, start: number) => void;
  seam: (id: string) => void;
  suggestion: (id: string) => void;
  seekTurn: (turnId: string) => void;
  speaker: (turnId: string, anchor: HTMLElement) => void;
};

/** Every place's lines, in the body's scrolling space. */
export type Measured = (StopRects | null)[];

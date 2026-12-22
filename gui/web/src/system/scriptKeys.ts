import type { KeyboardEvent, RefObject } from "react";
import type { Measured, ScriptLive } from "./scriptLive";
import { stopContaining, within } from "./scriptPieces";
import {
  horizontalStep,
  isLeftKey,
  isNavKey,
  isVerticalKey,
  type MarginControl,
  marginStep,
  navigate,
  spanOf,
  stepEdge,
} from "./scriptSelection";

/**
 * The keys the pane owns on its words, cut pills, suggested runs and margin
 * controls; `ScriptPaneProps` states the contract.
 */

/** What a key on a stop or a margin control acts on. */
export type ScriptKeyTarget = {
  liveRef: RefObject<ScriptLive>;
  marginRegistryRef: RefObject<Map<string, HTMLElement>>;
  /** The x that Up and Down keep to. */
  goalXRef: RefObject<number | null>;
  caretRef: RefObject<number | null>;
  focusStop: (start: number) => void;
  measure: () => Measured;
};

/** A handled key stops here: the window keymap must not also act on it. */
const handled = (event: KeyboardEvent<HTMLElement>) => {
  event.preventDefault();
  event.stopPropagation();
};

function marginAtTop(pane: ScriptKeyTarget, turnId: string, index: number) {
  const entry = pane.liveRef.current.margin.get(turnId);
  const control = entry?.controls[index];
  if (control)
    pane.marginRegistryRef.current.get(`${control}:${turnId}`)?.focus();
}

export function handleMarginKey(
  pane: ScriptKeyTarget,
  event: KeyboardEvent<HTMLElement>,
  turnId: string,
  control: MarginControl,
) {
  const { liveRef, focusStop } = pane;
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) {
    return;
  }
  const entry = liveRef.current.margin.get(turnId);
  if (!entry) return;
  const move = marginStep(
    entry.controls,
    entry.controls.indexOf(control),
    event.key,
  );
  if (!move) return;
  handled(event);
  if (move.kind === "control") marginAtTop(pane, turnId, move.at);
  else if (move.kind === "text") focusStop(entry.first);
  else if (entry.before !== undefined) focusStop(entry.before);
}

export function handleStopKey(
  pane: ScriptKeyTarget,
  event: KeyboardEvent<HTMLElement>,
  start: number,
) {
  const { liveRef, goalXRef, caretRef, focusStop, measure } = pane;
  if (event.ctrlKey || event.metaKey) return;
  const now = liveRef.current;
  if (event.altKey) {
    const jump =
      !event.shiftKey && event.key === "ArrowDown"
        ? now.props.onNextUnsure
        : !event.shiftKey && event.key === "ArrowUp"
          ? now.props.onPreviousUnsure
          : undefined;
    if (jump) {
      handled(event);
      jump();
      return;
    }
    const step = event.shiftKey ? horizontalStep(event.key) : null;
    if (step === null) return;
    handled(event);
    const next = stepEdge(now.stops, now.selection, "start", step);
    if (next) now.props.onSelect?.(next);
    return;
  }
  if (event.key === "Escape") {
    if (!now.selection) {
      if (stopContaining(now.stops, start)?.kind === "cut")
        now.props.onUnselectedSeamEscape?.();
      return;
    }
    if (!now.props.onClearSelection) return;
    handled(event);
    now.props.onClearSelection();
    return;
  }
  if (
    event.key === "Backspace" &&
    !event.shiftKey &&
    !event.repeat &&
    !now.selection &&
    now.ownCaret !== undefined &&
    now.props.onDeleteBefore?.(now.ownCaret)
  ) {
    handled(event);
    return;
  }
  if (event.key === "F2" && !event.shiftKey) {
    if (!now.props.onFixText) return;
    if (stopContaining(now.stops, start)?.kind !== "word") return;
    handled(event);
    const selected = spanOf(now.selection);
    if (selected && within(selected, start)) {
      now.props.onFixText(selected, "f2");
      return;
    }
    caretRef.current = start;
    now.props.onSelect?.({ kind: "words", anchor: start, head: start });
    now.props.onFixText({ start, end: start }, "f2");
    return;
  }
  if (event.key === "Enter" && !event.shiftKey) {
    if (stopContaining(now.stops, start)?.kind !== "word") return;
    handled(event);
    const selected = spanOf(now.selection);
    if (selected && within(selected, start)) {
      if (now.props.onFixText) now.props.onFixText(selected, "enter");
      else now.props.onPrimary?.();
      return;
    }
    caretRef.current = start;
    now.props.onSelect?.({ kind: "words", anchor: start, head: start });
    now.props.onSeek?.(start);
    return;
  }
  if (!isNavKey(event.key)) return;
  handled(event);
  const at = now.stopPos.get(start);
  if (at === undefined) return;
  const turnId = now.marginAt.get(start);
  if (turnId && isLeftKey(event.key) && !event.shiftKey) {
    marginAtTop(pane, turnId, 0);
    return;
  }
  const vertical = isVerticalKey(event.key)
    ? (() => {
        const rects = measure();
        const lines = rects[at];
        const here = event.key === "ArrowDown" ? lines?.at(-1) : lines?.[0];
        return {
          rects,
          goalX: goalXRef.current ?? (here ? (here.left + here.right) / 2 : 0),
        };
      })()
    : undefined;
  const moved = navigate(
    now.stops,
    at,
    event.key,
    event.shiftKey,
    now.selection,
    vertical,
  );
  const movedStop = moved ? now.stops[moved.to] : undefined;
  if (!moved || !movedStop) return;
  goalXRef.current = vertical?.goalX ?? null;
  focusStop(movedStop.start);
  if (moved.selection) {
    now.props.onSelect?.(moved.selection);
  } else if (moved.caret !== undefined) {
    caretRef.current = moved.caret;
    now.props.onCaret?.(moved.caret, "key");
  }
}

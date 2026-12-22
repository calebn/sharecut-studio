import {
  type Dispatch,
  type RefObject,
  type SetStateAction,
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
} from "react";
import { handScrollRegistry } from "../state/handScrollRegistry";
import { isDoubleTap } from "./scriptGesture";
import {
  handleMarginKey,
  handleStopKey,
  type ScriptKeyTarget,
} from "./scriptKeys";
import type { Measured, ScriptActions, ScriptLive } from "./scriptLive";
import {
  type ScriptSelection,
  stopContaining,
  type WordsSelection,
} from "./scriptPieces";
import {
  extendTo,
  nearestStop,
  sentenceSpan,
  snapWordAt,
} from "./scriptSelection";
import { focusable } from "./useScriptFocus";
import { type GestureControl, useScriptGestures } from "./useScriptGestures";

/**
 * What a click, a tap, a pointer gesture or a key on the pane's words does.
 * Returns handlers with one identity for the pane's life.
 */
export function useScriptActions({
  bodyRef,
  registryRef,
  marginRegistryRef,
  liveRef,
  selectionViewportRef,
  selectionHost,
  gesturesActive,
  setDraft,
  setFocused,
  focusStop,
  focusInternally,
  measure,
  captureReadingPosition,
}: {
  bodyRef: RefObject<HTMLDivElement | null>;
  registryRef: RefObject<Map<number, HTMLElement>>;
  marginRegistryRef: RefObject<Map<string, HTMLElement>>;
  liveRef: RefObject<ScriptLive>;
  selectionViewportRef: RefObject<"idle" | "active">;
  selectionHost: ScriptSelection | null;
  gesturesActive: boolean;
  setDraft: Dispatch<SetStateAction<WordsSelection | null>>;
  setFocused: (index: number) => void;
  focusStop: (start: number, preventScroll?: boolean) => void;
  focusInternally: (
    element: HTMLElement | null | undefined,
    options?: FocusOptions,
  ) => void;
  measure: () => Measured;
  captureReadingPosition: () => void;
}): ScriptActions {
  const caretRef = useRef<number | null>(null);
  const goalXRef = useRef<number | null>(null);
  const lastTap = useRef<{ index: number; at: number } | null>(null);
  useLayoutEffect(() => {
    if (selectionHost === null) lastTap.current = null;
  }, [selectionHost]);

  const landOn = useCallback(
    (index: number) => {
      goalXRef.current = null;
      setFocused(index);
      focusInternally(focusable(registryRef.current.get(index)), {
        preventScroll: true,
      });
    },
    [focusInternally, registryRef, setFocused],
  );

  const tapWord = useCallback(
    (index: number, mouseDetail?: number) => {
      landOn(index);
      const now = liveRef.current;
      caretRef.current = index;
      now.props.onCaret?.(index, "tap");
      now.props.onSeek?.(index);
      if (mouseDetail !== undefined) {
        if (mouseDetail === 2) {
          now.props.onSelect?.({ kind: "words", anchor: index, head: index });
        }
        if (mouseDetail >= 3) {
          const turn = now.turns.find((t) =>
            t.words.some((word) => word.index === index),
          );
          const sentence = turn && sentenceSpan(turn.words, index);
          if (sentence) {
            now.props.onSelect?.({
              kind: "words",
              anchor: sentence.start,
              head: sentence.end,
            });
          }
        }
        return;
      }
      const at = Date.now();
      const double = isDoubleTap(lastTap.current, index, at);
      lastTap.current = double ? null : { index, at };
      if (!double) return;
      if (now.props.onFixText) {
        now.props.onFixText({ start: index, end: index }, "double-tap");
      } else {
        now.props.onSelect?.({ kind: "words", anchor: index, head: index });
      }
    },
    [landOn, liveRef],
  );

  const control = useMemo<GestureControl>(
    () => ({
      wordAt: (target) => {
        const el = target.closest<HTMLElement>("[data-stop]");
        if (!el || !bodyRef.current?.contains(el)) return null;
        const now = liveRef.current;
        const at = now.stopPos.get(Number(el.dataset.stop));
        const stop = at !== undefined ? now.stops[at] : undefined;
        return stop?.kind === "word" ? stop.start : null;
      },
      stopAt: (x, y) => {
        const body = bodyRef.current;
        if (!body) return null;
        const now = liveRef.current;
        const hit = document
          .elementFromPoint?.(x, y)
          ?.closest<HTMLElement>("[data-stop]");
        if (hit && body.contains(hit)) {
          const at = now.stopPos.get(Number(hit.dataset.stop));
          if (at !== undefined) return now.stops[at] ?? null;
        }
        const origin = body.getBoundingClientRect();
        const at = nearestStop(
          measure(),
          x - origin.left + body.scrollLeft,
          y - origin.top + body.scrollTop,
        );
        return at === null ? null : (now.stops[at] ?? null);
      },
      snapAt: (x, y) =>
        bodyRef.current
          ? snapWordAt(bodyRef.current, measure(), liveRef.current.stops, x, y)
          : null,
      tap: (index) => tapWord(index),
      anchorFor: (index, shift) => {
        const now = liveRef.current;
        if (!shift) return index;
        return now.selection?.kind === "words"
          ? now.selection.anchor
          : (now.ownCaret ?? caretRef.current ?? index);
      },
      start: (anchor, gesture) => {
        const accepted =
          liveRef.current.props.onSelectionStart?.(anchor, gesture) !== false;
        selectionViewportRef.current = accepted ? "active" : "idle";
        if (accepted) captureReadingPosition();
        return accepted;
      },
      draft: (next) =>
        setDraft((prev) =>
          prev?.anchor === next?.anchor && prev?.head === next?.head
            ? prev
            : next,
        ),
      change: (anchor, head, gesture) => {
        captureReadingPosition();
        liveRef.current.props.onSelectionChange?.(anchor, head, gesture);
      },
      end: (anchor, head, gesture, committed) => {
        setDraft(null);
        const now = liveRef.current;
        captureReadingPosition();
        selectionViewportRef.current = "idle";
        now.props.onSelectionEnd?.(anchor, head, { ...gesture, committed });
        if (!committed) return;
        goalXRef.current = null;
        caretRef.current = anchor;
        const reached = stopContaining(now.stops, head);
        if (reached) focusStop(reached.start, true);
        now.props.onSelect?.({ kind: "words", anchor, head });
      },
      scrolled: () => {
        captureReadingPosition();
        handScrollRegistry.mark("script");
        liveRef.current.props.onUserScroll?.();
      },
    }),
    [
      captureReadingPosition,
      measure,
      focusStop,
      tapWord,
      bodyRef,
      liveRef,
      selectionViewportRef,
      setDraft,
    ],
  );
  const gestures = useScriptGestures(bodyRef, gesturesActive, control);

  return useMemo<ScriptActions>(() => {
    const keys: ScriptKeyTarget = {
      liveRef,
      marginRegistryRef,
      goalXRef,
      caretRef,
      focusStop,
      measure,
    };
    return {
      register: (start, el) => {
        if (el) registryRef.current.set(start, el);
        else registryRef.current.delete(start);
      },
      registerMargin: (turnId, control, el) => {
        const name = `${control}:${turnId}`;
        if (el) marginRegistryRef.current.set(name, el);
        else marginRegistryRef.current.delete(name);
      },
      marginKey: (event, turnId, control) =>
        handleMarginKey(keys, event, turnId, control),
      click: (index, event) => {
        if (gestures.consumeClick()) return;
        const shift = event.shiftKey;
        const now = liveRef.current;
        if (shift) {
          landOn(index);
          const anchor =
            now.selection?.kind === "words"
              ? now.selection.anchor
              : (now.ownCaret ?? caretRef.current ?? index);
          now.props.onSelect?.(
            extendTo(
              anchor,
              stopContaining(now.stops, index) ?? {
                start: index,
                end: index,
              },
            ),
          );
          return;
        }
        tapWord(
          index,
          gestures.lastKind.current === "mouse" ? event.detail : undefined,
        );
      },
      key: (event, start) => handleStopKey(keys, event, start),
      seam: (id) => liveRef.current.props.onSeamSelect?.(id),
      suggestion: (id) => liveRef.current.props.onSuggestionSelect?.(id),
      seekTurn: (turnId) => liveRef.current.props.onSeekTurn?.(turnId),
      speaker: (turnId, anchor) =>
        liveRef.current.props.onSpeaker?.(turnId, anchor),
    };
  }, [
    measure,
    focusStop,
    landOn,
    tapWord,
    gestures,
    liveRef,
    registryRef,
    marginRegistryRef,
  ]);
}

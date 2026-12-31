import {
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  type ScriptStop,
  type ScriptTurn,
  stopContaining,
} from "./scriptPieces";
import type { ScriptPaneReadingPositionBinding } from "./scriptReading";

export const focusable = (el: HTMLElement | undefined) =>
  el?.matches("button") ? el : el?.querySelector<HTMLElement>("button");

/** Which stop holds the pane's one tab stop, and how the pane moves focus itself. */
export function useScriptFocus({
  registryRef,
  turns,
  stops,
  stopPos,
  ownCaret,
  playingList,
  readingPosition,
  readingPositionRef,
  captureReadingPosition,
}: {
  registryRef: RefObject<Map<number, HTMLElement>>;
  turns: readonly ScriptTurn[];
  stops: readonly ScriptStop[];
  stopPos: ReadonlyMap<number, number>;
  ownCaret: number | undefined;
  playingList: readonly number[];
  readingPosition: ScriptPaneReadingPositionBinding | undefined;
  readingPositionRef: RefObject<ScriptPaneReadingPositionBinding | undefined>;
  captureReadingPosition: (preferredIndex?: number) => void;
}) {
  const [focused, setFocused] = useState<number | null>(null);
  const internalFocus = useRef(false);
  const focusInternally = useCallback(
    (element: HTMLElement | null | undefined, options?: FocusOptions) => {
      const previous = internalFocus.current;
      internalFocus.current = true;
      try {
        if (options) element?.focus(options);
        else element?.focus();
      } finally {
        internalFocus.current = previous;
      }
    },
    [],
  );

  const tabStop = useMemo(() => {
    if (focused !== null && stopPos.has(focused)) return focused;
    const saved = readingPosition?.restore
      ? readingPosition.getPosition()
      : null;
    if (
      saved?.kind === "word" &&
      saved.intent === "focus" &&
      (!saved.turns || saved.turns === turns) &&
      stopPos.has(saved.index)
    )
      return saved.index;
    return (
      stopContaining(stops, ownCaret)?.start ??
      stopContaining(stops, playingList[0])?.start ??
      stops[0]?.start ??
      -1
    );
  }, [focused, stopPos, stops, ownCaret, playingList, readingPosition, turns]);

  const focusStop = useCallback(
    (start: number, preventScroll = false) => {
      setFocused(start);
      const word = focusable(registryRef.current.get(start));
      focusInternally(word, { preventScroll });
      if (!preventScroll && readingPositionRef.current?.restore) {
        captureReadingPosition(start);
      }
    },
    [captureReadingPosition, focusInternally, registryRef, readingPositionRef],
  );

  return {
    focused,
    setFocused,
    internalFocus,
    tabStop,
    focusInternally,
    focusStop,
  };
}

/**
 * Keeps track of focus in the body and hands it on when a re-render removes
 * the focused stop. Its own hook so the pane runs it after the reading
 * position has been restored.
 */
export function useFocusKeeping({
  bodyRef,
  registryRef,
  readingPositionRef,
  captureReadingPosition,
  bodyShown,
  editStart,
  stops,
  focus,
}: {
  bodyRef: RefObject<HTMLDivElement | null>;
  registryRef: RefObject<Map<number, HTMLElement>>;
  readingPositionRef: RefObject<ScriptPaneReadingPositionBinding | undefined>;
  captureReadingPosition: (preferredIndex?: number) => void;
  bodyShown: boolean;
  editStart: number | undefined;
  stops: readonly ScriptStop[];
  focus: ReturnType<typeof useScriptFocus>;
}) {
  const { focused, setFocused, internalFocus, focusInternally } = focus;
  const editedAt = useRef<number | null>(null);
  const inside = useRef(false);

  useEffect(() => {
    const body = bodyRef.current;
    if (!body) return;
    let active = true;
    let latestFocus: FocusEvent | null = null;
    const onFocusIn = (event: FocusEvent) => {
      latestFocus = event;
      inside.current = true;
      if (!(event.target instanceof HTMLElement)) return;
      const stop = event.target.closest<HTMLElement>("[data-stop]");
      if (!stop) return;
      const index = Number(stop.dataset.stop);
      setFocused(index);
      if (internalFocus.current || !readingPositionRef.current?.restore) return;
      const target = event.target;
      queueMicrotask(() => {
        if (
          !active ||
          latestFocus !== event ||
          bodyRef.current !== body ||
          !body.isConnected ||
          document.activeElement !== target ||
          registryRef.current.get(index) !== stop ||
          !body.contains(stop) ||
          !readingPositionRef.current?.restore
        )
          return;
        captureReadingPosition(index);
      });
    };
    const onFocusOut = (event: FocusEvent) => {
      const el = event.target;
      if (!(el instanceof HTMLElement)) return;
      // Removing the focused element can fire this too; only a live element means focus left.
      queueMicrotask(() => {
        if (el.isConnected && !body.contains(document.activeElement))
          inside.current = false;
      });
    };
    inside.current = body.contains(document.activeElement);
    body.addEventListener("focusin", onFocusIn);
    body.addEventListener("focusout", onFocusOut);
    return () => {
      active = false;
      body.removeEventListener("focusin", onFocusIn);
      body.removeEventListener("focusout", onFocusOut);
    };
  }, [
    bodyShown,
    captureReadingPosition,
    bodyRef,
    registryRef,
    readingPositionRef,
    internalFocus,
    setFocused,
  ]);

  useLayoutEffect(() => {
    const closedAt = editStart === undefined ? editedAt.current : null;
    editedAt.current = editStart ?? null;
    const from = closedAt ?? focused;
    if (!inside.current || from === null) return;
    const active = document.activeElement;
    if (active && active !== document.body) return;
    const heir =
      stopContaining(stops, from) ??
      stops.find((stop) => stop.start >= from) ??
      stops[stops.length - 1];
    if (!heir) return;
    // The reader may have scrolled away; only the reading position moves the body.
    focusInternally(focusable(registryRef.current.get(heir.start)), {
      preventScroll: true,
    });
  });
}

import { type RefObject, useCallback, useLayoutEffect, useRef } from "react";
import type { ScriptLive } from "./scriptLive";
import {
  type ScriptPaneReadingPosition,
  type ScriptPaneReadingPositionBinding,
  sampleReadingViewport,
} from "./scriptReading";
import {
  acceptReadingPosition,
  EMPTY_READING_OWNERSHIP,
  type ReadingScrollOwnership,
} from "./scriptReadingOwnership";

/** Saves where the reader is into the host's binding, when there is one. */
export function useReadingBookmark({
  bodyRef,
  registryRef,
  liveRef,
  readingPosition,
}: {
  bodyRef: RefObject<HTMLDivElement | null>;
  registryRef: RefObject<Map<number, HTMLElement>>;
  liveRef: RefObject<ScriptLive>;
  readingPosition: ScriptPaneReadingPositionBinding | undefined;
}) {
  const readingOwnershipRef = useRef<ReadingScrollOwnership>(
    EMPTY_READING_OWNERSHIP,
  );
  const attachBody = useCallback(
    (body: HTMLDivElement | null) => {
      if (bodyRef.current !== body)
        readingOwnershipRef.current = EMPTY_READING_OWNERSHIP;
      bodyRef.current = body;
    },
    [bodyRef],
  );
  const readingPositionRef = useRef(readingPosition);

  const sampleReading = useCallback(
    (body: HTMLElement) => {
      const position = readingPositionRef.current?.getPosition();
      const anchor =
        position?.kind === "word" &&
        (!position.turns || position.turns === liveRef.current.turns)
          ? registryRef.current.get(position.index)
          : undefined;
      return sampleReadingViewport(body, anchor);
    },
    [registryRef, liveRef],
  );

  /** Where a follower was last looking; handed to the binding if a refresh asks to restore it. */
  const followerPlace = useRef<(() => void) | null>(null);
  const serializeReadingPosition = useCallback(
    (preferredIndex?: number, aside = false) => {
      const body = bodyRef.current;
      const binding = readingPositionRef.current;
      if (!body || !binding || !body.isConnected) return;
      const bounds = body.getBoundingClientRect();
      const publish = (
        position: ScriptPaneReadingPosition,
        element?: HTMLElement,
        rect?: DOMRect,
      ) => {
        if (aside) {
          followerPlace.current = () => binding.capture(position);
          return;
        }
        const state = readingOwnershipRef.current;
        if (state.physical)
          readingOwnershipRef.current = {
            ...state,
            physical: {
              ...state.physical,
              reference:
                element && rect
                  ? {
                      element,
                      top: rect.top - bounds.top + body.scrollTop,
                      height: rect.height,
                    }
                  : null,
            },
          };
        binding.capture(position);
      };
      const preferred =
        preferredIndex === undefined
          ? undefined
          : {
              index: preferredIndex,
              element: registryRef.current.get(preferredIndex),
            };
      const preferredRect = preferred?.element?.getBoundingClientRect();
      if (
        preferred?.element &&
        body.contains(preferred.element) &&
        preferredRect &&
        preferredRect.top < bounds.bottom &&
        preferredRect.bottom > bounds.top
      ) {
        const position: ScriptPaneReadingPosition = {
          kind: "word",
          index: preferred.index,
          intent: "focus",
          offset: preferredRect.top - bounds.top,
          fallbackTop: body.scrollTop,
          turns: liveRef.current.turns,
        };
        publish(position, preferred.element, preferredRect);
        return;
      }
      const stops = liveRef.current.stops;
      let low = 0;
      let high = stops.length;
      while (low < high) {
        const middle = (low + high) >>> 1;
        const stop = stops[middle];
        const word = stop && registryRef.current.get(stop.start);
        if (!word || !body.contains(word)) {
          low = middle + 1;
          continue;
        }
        if (word.getBoundingClientRect().bottom <= bounds.top) low = middle + 1;
        else high = middle;
      }
      const stop = stops[low];
      const word = stop ? registryRef.current.get(stop.start) : undefined;
      const rect = word?.getBoundingClientRect();
      if (stop && rect && rect.top < bounds.bottom) {
        const visibleAlternates: { index: number; offset: number }[] = [];
        // A word cut off by the top edge is not what they read: list the first
        // word shown whole too, even when it is in the same turn.
        const touchedTurns = new Set(
          rect.top < bounds.top ? [] : [word?.closest("[data-turn-id]")],
        );
        for (let at = low + 1; at < stops.length; at++) {
          const candidate = stops[at]!;
          const element = registryRef.current.get(candidate.start);
          if (candidate.kind !== "word" || !element || !body.contains(element))
            continue;
          const turn = element.closest("[data-turn-id]");
          if (!turn || touchedTurns.has(turn)) continue;
          const box = element.getBoundingClientRect();
          if (box.top >= bounds.bottom) break;
          if (box.top < bounds.top || box.bottom > bounds.bottom) continue;
          touchedTurns.add(turn);
          visibleAlternates.push({
            index: candidate.start,
            offset: box.top - bounds.top,
          });
        }
        const position: ScriptPaneReadingPosition = {
          kind: "word",
          index: stop.start,
          offset: rect.top - bounds.top,
          ...(visibleAlternates.length ? { visibleAlternates } : {}),
          fallbackTop: body.scrollTop,
          turns: liveRef.current.turns,
        };
        publish(position, word, rect);
        return;
      }
      const position: ScriptPaneReadingPosition = {
        kind: "scroll",
        top: body.scrollTop,
      };
      publish(position);
    },
    [bodyRef, registryRef, liveRef],
  );

  useLayoutEffect(() => {
    const resumesFollowing =
      readingPositionRef.current?.restore && !readingPosition?.restore;
    const holdsStill =
      readingPositionRef.current?.restore === false &&
      readingPosition?.restore === true &&
      readingPosition.getPosition() === null;
    if (holdsStill) followerPlace.current?.();
    readingPositionRef.current = readingPosition;
    // The hold is over: note where the follower is now for the next one.
    if (resumesFollowing) serializeReadingPosition(undefined, true);
    if (!readingPosition) {
      readingOwnershipRef.current = EMPTY_READING_OWNERSHIP;
    } else if (resumesFollowing) {
      const body = bodyRef.current;
      if (body?.isConnected)
        readingOwnershipRef.current = acceptReadingPosition(
          readingOwnershipRef.current,
          sampleReadingViewport(body, undefined),
        );
    }
  }, [readingPosition, serializeReadingPosition, bodyRef]);

  const captureReadingPosition = useCallback(
    (preferredIndex?: number) => {
      const body = bodyRef.current;
      if (!body?.isConnected || !readingPositionRef.current) return;
      readingOwnershipRef.current = acceptReadingPosition(
        readingOwnershipRef.current,
        sampleReading(body),
      );
      serializeReadingPosition(preferredIndex);
    },
    [serializeReadingPosition, sampleReading, bodyRef],
  );

  /** A scroll the pane made itself, from `before`, is not the reader's. */
  const acceptOwnScroll = useCallback(
    (body: HTMLElement, before: number) => {
      if (readingPositionRef.current && body.scrollTop !== before)
        readingOwnershipRef.current = acceptReadingPosition(
          readingOwnershipRef.current,
          sampleReading(body),
        );
    },
    [sampleReading],
  );

  return {
    attachBody,
    readingOwnershipRef,
    readingPositionRef,
    sampleReading,
    serializeReadingPosition,
    captureReadingPosition,
    acceptOwnScroll,
  };
}

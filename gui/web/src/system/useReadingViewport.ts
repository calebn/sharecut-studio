import {
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useState,
} from "react";
import { handScrollRegistry } from "../state/handScrollRegistry";
import { useResizeObserver } from "../ui/useResizeObserver";
import type { ScriptLive } from "./scriptLive";
import type { ScriptTurn, WordsSelection } from "./scriptPieces";
import {
  elementClipped,
  readingObservationTargets,
  type ScriptPaneReadingPositionBinding,
} from "./scriptReading";
import {
  advanceReading,
  EMPTY_READING_OWNERSHIP,
  NO_READING_EVIDENCE,
  type ReadingBoundary,
} from "./scriptReadingOwnership";
import type { useReadingBookmark } from "./useReadingBookmark";

/**
 * On every scroll, input, resize or new text, decides whether the reader moved
 * (save the place) or the layout did (put the place back).
 */
export function useReadingViewport({
  bookmark,
  bodyRef,
  registryRef,
  liveRef,
  selectionViewportRef,
  grabbedRef,
  turns,
  bodyShown,
  readingPosition,
  isUserScroll,
}: {
  bookmark: ReturnType<typeof useReadingBookmark>;
  bodyRef: RefObject<HTMLDivElement | null>;
  registryRef: RefObject<Map<number, HTMLElement>>;
  liveRef: RefObject<ScriptLive>;
  selectionViewportRef: RefObject<"idle" | "active">;
  grabbedRef: RefObject<WordsSelection | null>;
  turns: readonly ScriptTurn[];
  bodyShown: boolean;
  readingPosition: ScriptPaneReadingPositionBinding | undefined;
  isUserScroll: () => boolean;
}) {
  const {
    readingOwnershipRef,
    readingPositionRef,
    sampleReading,
    serializeReadingPosition,
    captureReadingPosition,
    acceptOwnScroll,
  } = bookmark;

  /** A gesture or a grip holds the selection, so a scroll now is not the reader's. */
  const isHeld = useCallback(
    () =>
      selectionViewportRef.current !== "idle" || grabbedRef.current !== null,
    [selectionViewportRef, grabbedRef],
  );

  const restoreReadingPosition = useCallback(() => {
    if (isHeld()) {
      captureReadingPosition();
      return;
    }
    const body = bodyRef.current;
    const position = readingPositionRef.current?.getPosition();
    if (!body || !position || position.kind === "wait") return;
    const before = body.scrollTop;
    let focusedAnchor: HTMLElement | null = null;
    let target =
      position.kind === "scroll" ? position.top : position.fallbackTop;
    if (
      position.kind === "word" &&
      (!position.turns || position.turns === liveRef.current.turns)
    ) {
      const anchor = registryRef.current.get(position.index);
      if (anchor && body.contains(anchor)) {
        const pane = body.getBoundingClientRect();
        const word = anchor.getBoundingClientRect();
        let offset = position.offset;
        if (
          position.intent === "focus" &&
          anchor.contains(document.activeElement)
        ) {
          focusedAnchor = anchor;
          const top = Math.max(0, -pane.top);
          const bottom = Math.min(
            body.clientHeight,
            pane.height,
            window.innerHeight - pane.top,
          );
          offset = Math.max(top, Math.min(offset, bottom - word.height));
        }
        target = body.scrollTop + word.top - pane.top - offset;
      }
    }
    const maximum = Math.max(0, body.scrollHeight - body.clientHeight);
    const next =
      body.scrollHeight > 0
        ? Math.min(maximum, Math.max(0, target))
        : Math.max(0, target);
    if (next !== body.scrollTop) {
      body.scrollTop = next;
    }
    if (focusedAnchor && elementClipped(focusedAnchor, true)) {
      focusedAnchor.scrollIntoView({
        block: "center",
        inline: "center",
        behavior: "instant",
      });
    }
    let focusAccepted = false;
    if (focusedAnchor && position.kind === "word") {
      const offset =
        focusedAnchor.getBoundingClientRect().top -
        body.getBoundingClientRect().top;
      if (Math.abs(offset - position.offset) > 0.5) {
        focusAccepted = true;
      }
    }
    acceptOwnScroll(body, before);
    if (focusAccepted && position.kind === "word")
      serializeReadingPosition(position.index);
  }, [
    captureReadingPosition,
    serializeReadingPosition,
    acceptOwnScroll,
    bodyRef,
    registryRef,
    liveRef,
    isHeld,
    readingPositionRef,
  ]);
  const reconcileViewport = useCallback(
    (boundary: ReadingBoundary) => {
      const body = bodyRef.current;
      const binding = readingPositionRef.current;
      if (!body?.isConnected) {
        readingOwnershipRef.current = EMPTY_READING_OWNERSHIP;
        return;
      }
      if (!binding) {
        if (boundary.kind === "scroll" && isUserScroll()) {
          handScrollRegistry.mark("script");
          liveRef.current.props.onUserScroll?.();
        }
        return;
      }
      const sample = sampleReading(body);
      const result = advanceReading(
        readingOwnershipRef.current,
        boundary,
        sample,
        binding.restore,
      );
      readingOwnershipRef.current = result.state;
      if (isHeld()) {
        if (result.state.touch)
          readingOwnershipRef.current = {
            ...result.state,
            touch: { ...result.state.touch, evidence: NO_READING_EVIDENCE },
          };
        serializeReadingPosition();
        return;
      }
      if (result.effect === "capture") {
        serializeReadingPosition();
        handScrollRegistry.mark("script");
        liveRef.current.props.onUserScroll?.();
      } else if (result.effect === "restore") restoreReadingPosition();
      else if (!binding.restore && boundary.kind === "scroll")
        // A follower has no bookmark: note where it looks, so a refresh can
        // hold it still.
        serializeReadingPosition(undefined, true);
    },
    [
      serializeReadingPosition,
      restoreReadingPosition,
      isUserScroll,
      sampleReading,
      bodyRef,
      liveRef,
      isHeld,
      readingPositionRef,
      readingOwnershipRef,
    ],
  );
  useLayoutEffect(() => {
    if (readingPosition) reconcileViewport({ kind: "geometry" });
  }, [bodyShown, turns, readingPosition, reconcileViewport]);
  useLayoutEffect(() => {
    const body = bodyRef.current;
    const binding = readingPositionRef.current;
    if (!bodyShown || !body || !binding?.restore || !binding.getPosition())
      return;
    const active = document.activeElement;
    if (
      active &&
      active !== document.body &&
      active !== document.documentElement &&
      !body.parentElement?.contains(active) &&
      !active.contains(body)
    )
      return;
    if (elementClipped(body, false)) {
      body.scrollIntoView({
        block: "nearest",
        inline: "nearest",
        behavior: "instant",
      });
    }
  }, [bodyShown, bodyRef, readingPositionRef]);
  const [readingTargets] = useState<Element[]>(() => []);
  useLayoutEffect(() => {
    const body = bodyRef.current;
    readingTargets.splice(
      0,
      readingTargets.length,
      ...(readingPosition && body?.isConnected
        ? readingObservationTargets(body)
        : []),
    );
  });
  useResizeObserver(
    readingTargets,
    (entries) => {
      if (entries.some((entry) => readingTargets.includes(entry.target)))
        reconcileViewport({ kind: "geometry" });
    },
    readingPosition != null,
  );
  const readingBound = readingPosition != null;
  useEffect(() => {
    if (!readingBound) return;
    const restore = () => reconcileViewport({ kind: "geometry" });
    document.fonts?.addEventListener("loadingdone", restore);
    window.addEventListener("resize", restore);
    return () => {
      document.fonts?.removeEventListener("loadingdone", restore);
      window.removeEventListener("resize", restore);
    };
  }, [readingBound, reconcileViewport]);

  useEffect(() => {
    if (!readingBound) return;
    const endScrollbar = (event: globalThis.PointerEvent) => {
      if (readingOwnershipRef.current.scrollbar.pointerId !== event.pointerId)
        return;
      reconcileViewport({
        kind: "input",
        input: {
          kind:
            event.type === "pointercancel"
              ? "scrollbar-cancel"
              : "scrollbar-end",
          pointerId: event.pointerId,
        },
      });
    };
    const cancelScrollbar = () => {
      const pointerId = readingOwnershipRef.current.scrollbar.pointerId;
      if (pointerId === null) return;
      reconcileViewport({
        kind: "input",
        input: { kind: "scrollbar-cancel", pointerId },
      });
    };
    const hideScrollbar = () => {
      if (document.hidden) cancelScrollbar();
    };
    window.addEventListener("blur", cancelScrollbar);
    document.addEventListener("visibilitychange", hideScrollbar);
    window.addEventListener("pointerup", endScrollbar);
    window.addEventListener("pointercancel", endScrollbar);
    return () => {
      window.removeEventListener("blur", cancelScrollbar);
      document.removeEventListener("visibilitychange", hideScrollbar);
      window.removeEventListener("pointerup", endScrollbar);
      window.removeEventListener("pointercancel", endScrollbar);
    };
  }, [readingBound, reconcileViewport, readingOwnershipRef]);

  return { reconcileViewport, isHeld };
}

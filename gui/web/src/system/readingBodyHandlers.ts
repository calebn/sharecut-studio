import type { HTMLAttributes } from "react";
import { isScrollKey } from "../hooks/useUserScrollIntent";
import type { ReadingBoundary } from "./scriptReadingOwnership";

/** The body's wheel, key, pointer and touch events, told to the reading position as input. */
export function readingBodyHandlers({
  reconcileViewport,
  isHeld,
}: {
  reconcileViewport: (boundary: ReadingBoundary) => void;
  isHeld: () => boolean;
}): HTMLAttributes<HTMLDivElement> {
  return {
    onWheel: (event) => {
      reconcileViewport({
        kind: "input",
        input:
          event.ctrlKey || event.defaultPrevented
            ? { kind: "reject-wheel" }
            : event.deltaY === 0
              ? { kind: "none" }
              : {
                  kind: "direction",
                  source: "wheel",
                  direction: event.deltaY < 0 ? "up" : "down",
                },
      });
    },
    onKeyDown: (event) => {
      const editable =
        event.target instanceof Element &&
        event.target.closest(
          "input, textarea, select, [contenteditable]:not([contenteditable='false'])",
        );
      reconcileViewport({
        kind: "input",
        input:
          !event.defaultPrevented &&
          !editable &&
          !event.ctrlKey &&
          !event.metaKey &&
          !event.altKey &&
          isScrollKey(event.key, event.target === event.currentTarget)
            ? {
                kind: "direction",
                source: "key",
                direction:
                  event.key === "PageUp" ||
                  event.key === "Home" ||
                  event.key === "ArrowUp" ||
                  (event.key === " " && event.shiftKey)
                    ? "up"
                    : "down",
              }
            : { kind: "none" },
      });
    },
    onPointerDown: (event) => {
      if (
        event.target !== event.currentTarget ||
        !event.isPrimary ||
        event.pointerType === "touch" ||
        event.button !== 0 ||
        event.defaultPrevented
      )
        return;
      reconcileViewport({
        kind: "input",
        input: {
          kind: "scrollbar-start",
          pointerId: event.pointerId,
        },
      });
    },
    onTouchStart: (event) => {
      const contact =
        event.touches.length === 1 && !event.defaultPrevented
          ? event.touches[0]
          : null;
      reconcileViewport({
        kind: "input",
        input: contact
          ? {
              kind: "touch-start",
              identifier: contact.identifier,
              y: contact.clientY,
            }
          : { kind: "touch-cancel" },
      });
    },
    onTouchMove: (event) => {
      const contact = event.touches.length === 1 ? event.touches[0] : null;
      reconcileViewport({
        kind: "input",
        input: contact
          ? {
              kind: "touch-move",
              identifier: contact.identifier,
              y: contact.clientY,
              blocked: event.defaultPrevented || isHeld(),
            }
          : { kind: "touch-cancel" },
      });
    },
    onTouchEnd: (event) => {
      const contact =
        event.changedTouches.length === 1 && event.touches.length === 0
          ? event.changedTouches[0]
          : null;
      reconcileViewport({
        kind: "input",
        input: contact
          ? { kind: "touch-end", identifier: contact.identifier }
          : { kind: "touch-cancel" },
      });
    },
    onTouchCancel: () => {
      reconcileViewport({
        kind: "input",
        input: { kind: "touch-cancel" },
      });
    },
  };
}

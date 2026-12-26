import { type RefObject, useLayoutEffect, useRef } from "react";
import { usePressedButtonFocus } from "./usePressedButtonFocus";
import type { VideoOverlaysModel } from "./useVideoOverlays";

type Overlays = VideoOverlaysModel["overlays"];

/** Where the keyboard goes once the list shows what was done. */
type NextPlace = {
  readonly shown: (overlays: Overlays) => boolean;
  readonly target: () => HTMLElement | null | undefined;
};

/** The page took the focus, or is about to: its button is gone or was just disabled. */
function focusIsLost(): boolean {
  const { activeElement: active } = document;
  return !active || active === document.body || active.matches(":disabled");
}

/**
 * Keeps the keyboard's place in the overlays. A closed form gives it to its overlay's Edit
 * button, a removed overlay to the next one's or to *listHeading*, and a button that was
 * disabled while it worked has it back. After an add, *addHeading* takes it when Add overlay
 * is disabled, since the next one needs another time or file first.
 */
export function useOverlayFocus(
  model: Pick<
    VideoOverlaysModel,
    "busy" | "loading" | "editingOverlayId" | "overlays"
  >,
  listHeading: RefObject<HTMLElement | null>,
  addHeading: RefObject<HTMLElement | null>,
) {
  const { busy, loading, editingOverlayId, overlays } = model;
  const onClickCapture = usePressedButtonFocus(busy || loading);
  const editButtons = useRef(new Map<string, HTMLButtonElement>());
  const next = useRef<NextPlace | null>(null);
  const wasEditing = useRef<string | null>(null);

  useLayoutEffect(() => {
    const closed = editingOverlayId === null ? wasEditing.current : null;
    wasEditing.current = editingOverlayId;
    if (closed !== null) {
      next.current ??= {
        shown: () => true,
        target: () => editButtons.current.get(closed) ?? listHeading.current,
      };
    }
    const place = next.current;
    if (!place || busy || !place.shown(overlays)) return;
    next.current = null;
    if (focusIsLost()) place.target()?.focus();
  }, [busy, editingOverlayId, listHeading, overlays]);

  return {
    /** For the element around the list and the forms. */
    onClickCapture,
    editButton: (id: string) => (button: HTMLButtonElement | null) => {
      if (button) editButtons.current.set(id, button);
      else editButtons.current.delete(id);
    },
    /** Call it before the overlay is removed. */
    removing: (id: string) => {
      const at = overlays.findIndex((overlay) => overlay.id === id);
      const beside = overlays[at + 1] ?? overlays[at - 1];
      next.current = {
        shown: (now) => !now.some((overlay) => overlay.id === id),
        target: () =>
          editButtons.current.get(beside?.id ?? "") ?? listHeading.current,
      };
    },
    /** Call it before one is added. */
    adding: () => {
      next.current = {
        shown: (now) => now !== overlays,
        target: () => addHeading.current,
      };
    },
  };
}

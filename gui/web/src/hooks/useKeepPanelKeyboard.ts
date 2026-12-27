import { type RefObject, useEffect, useLayoutEffect, useRef } from "react";
import { isOff } from "../utils/isOff";
import { useRestoreButtonFocus } from "./useRestoreButtonFocus";

const CONTROLS = "button, input, select, textarea";

type Place = {
  readonly control: Element;
  readonly row: Element | null;
  readonly card: Element | null;
};

const enabled = (area: Element | null, selector: string) =>
  area?.isConnected
    ? area.querySelector<HTMLElement>(
        `${selector}:enabled:not([aria-disabled='true'])`,
      )
    : null;

/** The control itself, or where it went what its row, then its card, has instead. */
function nextTo({ control, row, card }: Place): HTMLElement | null {
  if (control.isConnected && !isOff(control)) {
    return control as HTMLElement;
  }
  // The row went too, as with a removed file: the card has nothing that stands for it.
  if (!row?.isConnected) return null;
  return (
    enabled(row, "button[data-next]") ??
    enabled(row, "button") ??
    enabled(card, "button")
  );
}

/**
 * Keeps the keyboard in *panel* through an action that turns its buttons off: the pressed
 * one has it, or the one beside it where the action took that away. It
 * stays where it is for someone who went elsewhere meanwhile.
 */
export function useKeepPanelKeyboard(
  working: boolean,
  panel: RefObject<HTMLElement | null>,
): void {
  const place = useRef<Place | null>(null);
  const target = useRef<HTMLElement | null>(null);
  useEffect(() => {
    // A browser may drop the focus of a button that turns disabled without any event, so
    // this follows where the person goes, not where the focus is.
    const follow = ({ target: at, type }: Event) => {
      if (!(at instanceof Element)) return;
      // A dialog moves a lost focus to its Close button by itself.
      if (type === "focusin" && at.closest(".dialog-close")) return;
      const control = at.closest(CONTROLS);
      place.current =
        control && panel.current?.contains(control)
          ? {
              control,
              row: control.closest(".video-ingest-row"),
              card: control.closest("li"),
            }
          : null;
    };
    document.addEventListener("focusin", follow);
    document.addEventListener("pointerdown", follow);
    return () => {
      document.removeEventListener("focusin", follow);
      document.removeEventListener("pointerdown", follow);
    };
  }, [panel]);
  useLayoutEffect(() => {
    if (working) return;
    target.current = place.current && (nextTo(place.current) ?? panel.current);
  }, [panel, working]);
  useRestoreButtonFocus(working, target);
}

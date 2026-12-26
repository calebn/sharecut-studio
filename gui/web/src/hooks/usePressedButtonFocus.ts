import { useCallback, useRef } from "react";
import { useRestoreButtonFocus } from "./useRestoreButtonFocus";

/**
 * Gives the button that was pressed last its focus back after it was disabled while it worked.
 * The answer goes on the element around the buttons, as its `onClickCapture`.
 */
export function usePressedButtonFocus(working: boolean) {
  const pressed = useRef<HTMLElement | null>(null);
  useRestoreButtonFocus(working, pressed);
  return useCallback(({ target }: { readonly target: EventTarget }) => {
    pressed.current =
      target instanceof Element ? target.closest("button") : null;
  }, []);
}

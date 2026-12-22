import { useLayoutEffect } from "react";

/** The button pressed while it held focus, until focus has moved to its replacement. */
let pressed: HTMLButtonElement | null = null;

export function noteScriptFocusPress(button: HTMLButtonElement) {
  pressed = document.activeElement === button ? button : null;
}

/** Each way in or out of Script focus hides the pressed button, so focus moves to the other one. */
export function useScriptFocusHandoff(
  root: HTMLElement | null,
  scriptFocus: boolean,
) {
  useLayoutEffect(() => {
    const from = pressed;
    pressed = null;
    const active = document.activeElement;
    if (!from || (active !== from && active !== document.body)) return;
    const place = scriptFocus ? ".edit-script-focus-bar" : ".edit-corner";
    root
      ?.querySelector<HTMLElement>(`${place} .edit-script-focus-btn`)
      ?.focus();
  }, [root, scriptFocus]);
}

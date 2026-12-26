import { type RefObject, useLayoutEffect, useRef } from "react";

/** Whether the focus is on nothing, or on the Close button that a dialog gives it then. */
export function focusWasDropped(): boolean {
  const active = document.activeElement;
  return (
    !active ||
    active === document.body ||
    active.closest(".dialog-close") !== null
  );
}

/** A disabled button drops focus to the page; give it back once cleanup ends. */
export function useRestoreButtonFocus(
  working: boolean,
  primary: RefObject<HTMLElement | null>,
  fallback?: RefObject<HTMLElement | null>,
) {
  const was = useRef(false);
  useLayoutEffect(() => {
    const wasWorking = was.current;
    was.current = working;
    if (!wasWorking || working) return;
    if (focusWasDropped()) {
      const target = primary.current ?? fallback?.current ?? null;
      // Work can take minutes, and the person has scrolled on to read meanwhile.
      target?.focus({ preventScroll: true });
    }
  }, [working, primary, fallback]);
}

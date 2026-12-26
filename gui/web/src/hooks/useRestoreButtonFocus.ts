import { type RefObject, useLayoutEffect, useRef } from "react";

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
    const active = document.activeElement;
    if (
      !active ||
      active === document.body ||
      active.closest(".dialog-close")
    ) {
      const target = primary.current ?? fallback?.current ?? null;
      target?.focus();
    }
  }, [working, primary, fallback]);
}

import { useCallback, useLayoutEffect, useRef } from "react";

/**
 * Coalesces bursts of callbacks (such as `ResizeObserver` notifications) into a
 * single `requestAnimationFrame` pass, cancelling any pending frame on demand
 * or unmount. Falls back to running synchronously when `requestAnimationFrame`
 * is unavailable.
 */
export function useRafSchedule(callback: () => void): {
  readonly schedule: () => void;
  readonly cancel: () => void;
} {
  const rafRef = useRef(0);
  const callbackRef = useRef(callback);

  useLayoutEffect(() => {
    callbackRef.current = callback;
  });

  const cancel = useCallback(() => {
    if (rafRef.current && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(rafRef.current);
    }
    rafRef.current = 0;
  }, []);

  const schedule = useCallback(() => {
    if (typeof requestAnimationFrame !== "function") {
      callbackRef.current();
      return;
    }
    if (rafRef.current) return;
    rafRef.current = requestAnimationFrame(() => {
      rafRef.current = 0;
      callbackRef.current();
    });
  }, []);

  useLayoutEffect(() => cancel, [cancel]);

  return { schedule, cancel };
}

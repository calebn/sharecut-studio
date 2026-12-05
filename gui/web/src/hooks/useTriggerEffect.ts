import {
  type DependencyList,
  type EffectCallback,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";

function triggersEqual(
  prev: DependencyList | null,
  next: DependencyList,
): boolean {
  if (prev === null || prev.length !== next.length) return false;
  for (let i = 0; i < prev.length; i += 1) {
    if (!Object.is(prev[i], next[i])) return false;
  }
  return true;
}

/**
 * Runs `effect` on mount and whenever any entry in `triggers` changes (by
 * `Object.is`, or when `triggers.length` changes), using the latest committed
 * closure without requiring every read value or callback in `triggers`.
 * Cleans up the previous run before each re-run and on unmount (including
 * React StrictMode remounts).
 */
export function useTriggerEffect(
  effect: EffectCallback,
  triggers: DependencyList,
): void {
  const prevTriggersRef = useRef<DependencyList | null>(null);
  const cleanupRef = useRef<ReturnType<EffectCallback>>(undefined);

  useEffect(() => {
    if (triggersEqual(prevTriggersRef.current, triggers)) return;
    prevTriggersRef.current = triggers.slice();
    const prevCleanup = cleanupRef.current;
    cleanupRef.current = undefined;
    prevCleanup?.();
    cleanupRef.current = effect();
  });

  useEffect(
    () => () => {
      prevTriggersRef.current = null;
      const prevCleanup = cleanupRef.current;
      cleanupRef.current = undefined;
      prevCleanup?.();
    },
    [],
  );
}

/**
 * Layout-effect twin of `useTriggerEffect`: runs synchronously after DOM
 * mutations on mount and whenever `triggers` change, with the latest committed
 * closure and cleanups before each re-run and on unmount.
 */
export function useTriggerLayoutEffect(
  effect: EffectCallback,
  triggers: DependencyList,
): void {
  const prevTriggersRef = useRef<DependencyList | null>(null);
  const cleanupRef = useRef<ReturnType<EffectCallback>>(undefined);

  useLayoutEffect(() => {
    if (triggersEqual(prevTriggersRef.current, triggers)) return;
    prevTriggersRef.current = triggers.slice();
    const prevCleanup = cleanupRef.current;
    cleanupRef.current = undefined;
    prevCleanup?.();
    cleanupRef.current = effect();
  });

  useLayoutEffect(
    () => () => {
      prevTriggersRef.current = null;
      const prevCleanup = cleanupRef.current;
      cleanupRef.current = undefined;
      prevCleanup?.();
    },
    [],
  );
}

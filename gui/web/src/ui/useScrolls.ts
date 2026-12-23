import { type RefObject, useLayoutEffect, useState } from "react";
import { useResizeObserver } from "./useResizeObserver";

/** True while `ref` overflows its box, kept current as it or its content resizes. */
export function useScrolls(
  ref: RefObject<HTMLElement | null>,
  active: boolean,
): boolean {
  const [scrolls, setScrolls] = useState(false);
  const measure = () => {
    const element = ref.current;
    if (!element) return;
    const overflows =
      element.scrollHeight > element.clientHeight + 1 ||
      element.scrollWidth > element.clientWidth + 1;
    const keepsStopWhileFocused =
      element === element.ownerDocument.activeElement;
    setScrolls(overflows || keepsStopWhileFocused);
  };
  useLayoutEffect(() => {
    if (active) measure();
  });
  useResizeObserver(
    [ref, () => [...(ref.current?.children ?? [])]],
    measure,
    active,
  );
  return scrolls;
}

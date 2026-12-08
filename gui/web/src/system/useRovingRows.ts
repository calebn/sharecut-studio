import {
  type FocusEvent,
  type KeyboardEvent,
  type RefObject,
  useCallback,
  useLayoutEffect,
  useRef,
} from "react";

const ROW_CONTROL = "[data-row-control]";

const controlsIn = (root: HTMLElement | null) => [
  ...(root?.querySelectorAll<HTMLElement>(ROW_CONTROL) ?? []),
];

/**
 * Roving tabindex over the row controls of a list: ↑ ↓ Home End move between
 * them, skipping each row's verb. Focus leaving the list, or `openKey`
 * changing, hands the one tab stop back to the current row (the first row
 * while none is current).
 */
export function useRovingRows(
  root: RefObject<HTMLElement | null>,
  openKey: unknown,
  enabled = true,
) {
  const reset = useCallback(() => {
    const controls = controlsIn(root.current);
    const current =
      controls.find((c) => c.getAttribute("aria-current") === "true") ??
      controls[0];
    for (const control of controls)
      control.tabIndex = control === current ? 0 : -1;
  }, [root]);

  const lastKey = useRef(openKey);
  useLayoutEffect(() => {
    if (!enabled) return;
    const changed = lastKey.current !== openKey;
    lastKey.current = openKey;
    if (changed || !root.current?.contains(document.activeElement)) reset();
  });

  const keyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey)
      return;
    const controls = controlsIn(event.currentTarget);
    if (controls.length === 0) return;
    const target = event.target as HTMLElement;
    const item = target.closest("li");
    const from = controls.findIndex(
      (c) => c === target || (item !== null && item.contains(c)),
    );
    if (from < 0) return;
    const last = controls.length - 1;
    const to =
      event.key === "ArrowDown"
        ? Math.min(last, from + 1)
        : event.key === "ArrowUp"
          ? Math.max(0, from - 1)
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? last
              : null;
    if (to === null) return;
    event.preventDefault();
    const next = controls[to];
    if (!next) return;
    for (const control of controls)
      control.tabIndex = control === next ? 0 : -1;
    next.focus();
  };

  const blur = (event: FocusEvent<HTMLElement>) => {
    const into = event.relatedTarget;
    if (into instanceof Node && event.currentTarget.contains(into)) return;
    reset();
  };

  return { keyDown, blur };
}

import {
  type FocusEvent,
  type KeyboardEvent,
  type RefObject,
  useCallback,
  useLayoutEffect,
  useRef,
} from "react";

const ROW_CONTROL = "[data-row-control]";
/** A row's own action (Add chapter, Copy notes): a tab stop only on the row that holds the stop. */
const ROW_ACTION = "[data-row-action]";

const controlsIn = (root: HTMLElement | null) => [
  ...(root?.querySelectorAll<HTMLElement>(ROW_CONTROL) ?? []),
];

/**
 * Give `control` the list's one tab stop, or take it away. The row's action
 * follows its row, so Tab from the current row reaches that row's action and
 * no other row's (ARIA APG, a list with row actions; #6510 DA-02).
 */
function setStop(control: HTMLElement, on: boolean): void {
  control.tabIndex = on ? 0 : -1;
  for (const action of control
    .closest("li")
    ?.querySelectorAll<HTMLElement>(ROW_ACTION) ?? [])
    action.tabIndex = on ? 0 : -1;
}

export function useRovingRows(
  root: RefObject<HTMLElement | null>,
  openKey: unknown,
  enabled = true,
) {
  const reset = useCallback(() => {
    const controls = controlsIn(root.current);
    const current =
      controls.find(
        (c) =>
          c.getAttribute("aria-current") === "true" ||
          c.dataset.rovingCurrent === "true",
      ) ?? controls[0];
    for (const control of controls) setStop(control, control === current);
  }, [root]);

  const lastKey = useRef(openKey);
  useLayoutEffect(() => {
    if (!enabled) return;
    const changed = lastKey.current !== openKey;
    lastKey.current = openKey;
    if (changed || !root.current?.contains(document.activeElement)) reset();
    // Focus is inside and the stop stays where the arrows put it; a verb that
    // mounted since takes its row's stop, not the one its props gave it.
    else
      for (const control of controlsIn(root.current))
        setStop(control, control.tabIndex === 0);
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
    for (const control of controls) setStop(control, control === next);
    next.focus();
  };

  const blur = (event: FocusEvent<HTMLElement>) => {
    const into = event.relatedTarget;
    if (into instanceof Node && event.currentTarget.contains(into)) return;
    reset();
  };

  return { keyDown, blur };
}

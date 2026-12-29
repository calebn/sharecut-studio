import {
  type FocusEvent,
  type KeyboardEvent,
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import { horizontalStop } from "../ui/horizontalStop";

const CONTROL = "button:not(:disabled), a[href]";
const NOT_OF_THE_BAR =
  '[role="menu"], [role="dialog"], [aria-hidden="true"], [popover]';

const controlsIn = (root: HTMLElement | null) =>
  [...(root?.querySelectorAll<HTMLElement>(CONTROL) ?? [])].filter(
    (control) => {
      const outside = control.closest(NOT_OF_THE_BAR);
      return !outside || outside.contains(root);
    },
  );

function moveStop(controls: readonly HTMLElement[], stop: HTMLElement) {
  for (const control of controls) control.tabIndex = control === stop ? 0 : -1;
}

export function useToolbar(
  root: RefObject<HTMLElement | null>,
  enabled = true,
) {
  const used = useRef<{ control: HTMLElement; verb?: string } | null>(null);

  const sync = useCallback(() => {
    if (!enabled) return;
    const controls = controlsIn(root.current);
    const focused = controls.find((c) => c === document.activeElement);
    if (focused)
      used.current = { control: focused, verb: focused.dataset.verb };
    const last = used.current;
    const withVerb = (verb: string | undefined) =>
      verb ? controls.find((c) => c.dataset.verb === verb) : undefined;
    const next = last
      ? (controls.find((c) => c === last.control) ??
        withVerb(last.verb) ??
        withVerb("more") ??
        controls[0])
      : controls[0];
    if (next) moveStop(controls, next);
  }, [root, enabled]);

  useLayoutEffect(sync);
  useEffect(() => {
    const bar = root.current;
    if (!bar || !enabled) return;
    const observer = new MutationObserver(sync);
    observer.observe(bar, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ["disabled"],
    });
    return () => observer.disconnect();
  }, [root, enabled, sync]);

  if (!enabled) return { role: "group" as const };

  return {
    role: "toolbar" as const,
    onFocus: (event: FocusEvent<HTMLElement>) => {
      const controls = controlsIn(root.current);
      const control = event.target;
      if (!controls.includes(control)) return;
      used.current = { control, verb: control.dataset.verb };
      moveStop(controls, control);
    },
    onKeyDown: (event: KeyboardEvent<HTMLElement>) => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey)
        return;
      const controls = controlsIn(root.current);
      const target = event.target as HTMLElement;
      const onBar = target === root.current;
      const from = onBar
        ? controls.findIndex((control) => control.tabIndex === 0)
        : controls.indexOf(target);
      if (from < 0) return;
      const to = horizontalStop(event.key, from, controls.length);
      if (to === null) return;
      event.preventDefault();
      event.stopPropagation();
      const goesByEnd = event.key === "Home" || event.key === "End";
      controls[onBar && !goesByEnd ? from : to]?.focus();
    },
  };
}

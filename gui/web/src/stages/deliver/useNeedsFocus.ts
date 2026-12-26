import { type RefObject, useLayoutEffect, useRef } from "react";
import { isOff } from "../../ui/focusTarget";

export function useNeedsFocus(
  root: RefObject<HTMLElement | null>,
): (el: HTMLElement) => void {
  const held = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const el = held.current;
    const scope = root.current;
    if (!el || !scope) return;
    if (el.isConnected && !isOff(el)) return;
    held.current = null;
    const active = scope.ownerDocument.activeElement;
    if (active && active !== scope.ownerDocument.body && active !== el) return;
    const keyed = [
      ...scope.querySelectorAll<HTMLElement>("[data-focus-key]"),
    ].filter((candidate) => !isOff(candidate));
    const keys = (el.getAttribute("data-focus-then") ?? "").split(" ");
    const target =
      keys
        .map((key) =>
          keyed.find(
            (candidate) => candidate.getAttribute("data-focus-key") === key,
          ),
        )
        .find((candidate) => candidate !== undefined) ??
      scope.querySelector<HTMLElement>(
        ".fd-actions button:not(:disabled, [aria-disabled='true'])",
      );
    target?.focus({ preventScroll: true });
  });
  return (el) => {
    held.current = el;
  };
}

import { type RefObject, useLayoutEffect } from "react";
import { useFocusRescue } from "./useFocusRescue";

const CARRY_MS = 3000;

let carried = 0;

export function useBarFocusRescue(root: RefObject<HTMLElement | null>) {
  useFocusRescue(root, () => () => root.current);

  useLayoutEffect(() => {
    const bar = root.current;
    if (!bar) return;
    bar.tabIndex = -1;
    const active = document.activeElement;
    if (
      carried > 0 &&
      Date.now() - carried < CARRY_MS &&
      (!active || active === document.body)
    ) {
      bar.focus({ preventScroll: true });
    }
    carried = 0;
    return () => {
      if (bar.contains(document.activeElement)) carried = Date.now();
    };
  }, [root]);
}

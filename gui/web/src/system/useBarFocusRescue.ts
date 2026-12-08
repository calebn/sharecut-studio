import { type RefObject, useLayoutEffect } from "react";
import { useFocusRescue } from "./useFocusRescue";

const CARRY_MS = 3000;

let carried = 0;

export function resetBarFocusCarryForTests() {
  carried = 0;
}

function focusWhenLost(target: () => HTMLElement | null | undefined) {
  requestAnimationFrame(() => {
    const active = document.activeElement;
    const el = target();
    if (el?.isConnected && (!active || active === document.body)) {
      el.focus({ preventScroll: true });
    }
  });
}

export function useBarFocusRescue(root: RefObject<HTMLElement | null>) {
  useFocusRescue(root, () => () => {
    focusWhenLost(() => root.current);
    return null;
  });

  useLayoutEffect(() => {
    const bar = root.current;
    if (!bar) return;
    bar.tabIndex = -1;
    if (carried > 0 && Date.now() - carried < CARRY_MS)
      focusWhenLost(() => bar);
    carried = 0;
    return () => {
      if (!bar.contains(document.activeElement)) return;
      carried = Date.now();
      requestAnimationFrame(() => {
        const active = document.activeElement;
        if (active && active !== document.body) carried = 0;
      });
    };
  }, [root]);
}

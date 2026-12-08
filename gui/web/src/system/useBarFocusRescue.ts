import type { RefObject } from "react";
import { useFocusRescue } from "./useFocusRescue";

const FOCUSABLE = 'button:not([disabled]):not([aria-disabled="true"])';

export function useBarFocusRescue(root: RefObject<HTMLElement | null>) {
  useFocusRescue(root, (target) => {
    const all = [
      ...(root.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []),
    ];
    const following = all.slice(all.indexOf(target) + 1);
    return () =>
      following.find((el) => el.isConnected) ??
      root.current?.querySelector<HTMLElement>(FOCUSABLE) ??
      root.current;
  });
}
